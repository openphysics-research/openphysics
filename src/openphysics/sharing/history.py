"""Coverage from history, and the comparison an incoming checkpoint is planned against.

Integration history records which source states have already been considered;
the resulting snapshot records what was retained. Coverage is that record read
back: the draft covers its base whole within the scope it was adopted under, a
`full` pending source whole within its scope, and a `units` pending source's
listed units, and each checkpoint's provenance passes what it covers on to the
sources it names — a `full` entry what lies within its scope, a `units` entry
the units it lists. Pending sources take part before any Push, so the next Pull
recognizes work already considered in the workspace. Coverage is kept at
contribution-unit granularity; the contract's §"Contribution units" says which
contribution unit covers a Goal's members, for whoever reads a unit's answer.

Three questions are answered from it. Whether an incoming checkpoint is already
covered whole, which makes an ordinary repeat Pull a no-op. Which considered
checkpoints are the most recent ones the incoming material descends from, per
part of that material, so a Pull offers what is new relative to them and keeps
the workspace's treatment of the rest; several incomparable ones are returned as
they are, never merged into an invented ancestor. And what the history decided
about the units of a checkpoint and of its lineage, in the workspace's
identities, whose identity events an ordinary comparison against that
checkpoint maps through; and beside it, how a checkpoint's own lineage holds
the members of the checkpoints the draft covers, which aligns that checkpoint
to the workspace's lineages (ruling R36). The draft's side composes as a
checkpoint's lineage does: a pending row is in the workspace's identities, and
an entry of a checkpoint the history covers is read through the records about
that checkpoint.

Only manifests are read. A manifest an answer reads that has not arrived is
history the operation waits for, not evidence that two histories are
unrelated.

The sharing contract's §`history.py`, §"Provenance entries" and §"Draft
transitions", and item 3 of the design document's section 10, own these rules.
"""

from __future__ import annotations

import functools
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from ..errors import CheckpointIncompleteError, NotFoundError, ValidationError
from .bookkeeping import SCOPE_KEYS
from .canonical import is_import_id, parse_file_unit_id
from .families import SCOPE_KEY_BY_FAMILY, SHAPE_BY_FAMILY
from .origin import OriginStore
from .types import (
    ComparisonStates,
    FileAnchor,
    HeldIdentities,
    Holding,
    IdentityEvent,
    OriginDraft,
    PendingSource,
    ProvenanceEntry,
    RecordedDisposition,
    ScopeKey,
    UnitDisposition,
    UnitRef,
)


def covered_sources(origin: OriginStore, draft: OriginDraft) -> tuple[str, ...]:
    """Every checkpoint the draft's history covers, whole or in part, sorted."""
    history = _History(origin)
    considered, _ = _propagate(history, _draft_seeds(draft))
    history.require_arrived()
    return tuple(sorted(considered))


def is_covered(
    origin: OriginStore,
    draft: OriginDraft,
    checkpoint_id: str,
    scope: Sequence[ScopeKey],
) -> bool:
    """Whether the draft's history covers ``checkpoint_id`` whole within ``scope``.

    ``scope`` is bounded by the checkpoint's own: a category it does not carry
    has nothing to consider. Coverage only grows as more of the history is
    read, so a checkpoint the arrived history already covers is covered even
    while older manifests are still on their way; any other answer waits for
    them.
    """
    history = _History(origin)
    considered, _ = _propagate(history, _draft_seeds(draft))
    coverage = considered.get(checkpoint_id, _NOTHING)
    if coverage.whole is not None and set(scope) <= coverage.whole:
        return True
    asked = set(scope) & set(history.selected(checkpoint_id).scope)
    if coverage.whole is not None and asked <= coverage.whole:
        return True
    history.require_arrived()
    return False


def comparison_states(
    origin: OriginStore,
    draft: OriginDraft,
    incoming: str,
    *,
    revisit: Sequence[str] = (),
) -> ComparisonStates:
    """The most recent considered checkpoints the incoming material descends from.

    A checkpoint is eligible for the material the draft's history and the
    incoming checkpoint's lineage both cover it for, and is superseded where
    another eligible checkpoint, for the material it is eligible for, carries
    the same material from it.
    ``revisit`` sets the named checkpoints' considerations aside.
    """
    history = _History(origin)
    selected = history.selected(incoming)
    considered, _ = _propagate(
        history, _draft_seeds(draft), set_aside=frozenset(revisit)
    )
    lineage, _ = _propagate(history, {incoming: _whole(selected.scope)})
    history.require_arrived()

    eligible: dict[str, _Coverage] = {}
    for checkpoint_id, carried in lineage.items():
        both = considered.get(checkpoint_id, _NOTHING).intersect(carried)
        if not both.empty:
            eligible[checkpoint_id] = both
    _, superseded = _propagate(history, eligible)

    def most_recent(covers: _Predicate) -> tuple[str, ...]:
        return tuple(
            sorted(
                checkpoint_id
                for checkpoint_id, coverage in eligible.items()
                if covers(coverage)
                and not covers(superseded.get(checkpoint_id, _NOTHING))
            )
        )

    research = most_recent(lambda coverage: coverage.whole is not None)
    scopes: dict[ScopeKey, tuple[str, ...]] = {}
    for key in SCOPE_KEYS:
        answer = most_recent(
            lambda coverage, key=key: coverage.whole is not None
            and key in coverage.whole
        )
        if answer:
            scopes[key] = answer

    mentioned = {
        unit
        for coverage in (*eligible.values(), *superseded.values())
        for unit in coverage.units
    }
    units: dict[UnitRef, tuple[str, ...]] = {}
    for unit in sorted(mentioned, key=lambda unit: (unit.family, unit.unit_id)):
        answer = most_recent(lambda coverage, unit=unit: coverage.covers(unit))
        key = SCOPE_KEY_BY_FAMILY.get(unit.family)
        category = research if key is None else scopes.get(key, ())
        if answer != category:
            units[unit] = answer

    return ComparisonStates(
        incoming=incoming, research=research, scopes=scopes, units=units
    )


def recorded_dispositions(
    origin: OriginStore,
    draft: OriginDraft,
    source: str,
    *,
    revisit: Sequence[str] = (),
) -> tuple[RecordedDisposition, ...]:
    """What the draft's history decided about the units of ``source``'s lineage.

    The records are the draft's pending rows and the provenance entries of the
    checkpoints the history covers that name ``source`` or a checkpoint in its
    lineage, each counting for the units the draft covers through it and
    ``source`` carries from the checkpoint it names. They are answered in the
    workspace's identities: an entry of a checkpoint E is written in E's, and
    its substitutions answer as the workspace holds E's members (`_Holdings`).
    The draft's base is a record of its own, deciding every unit of the base as
    the base holds it.

    A record decides the units it lists, and a later record of the same
    checkpoint replaces an earlier one for those. Records of different
    checkpoints stand together, except that an identity event replaces an
    earlier record's event for the same member when it is later in both
    senses: its record is later, and the checkpoint its record names carries
    the earlier record's member from the checkpoint that record names, under
    the identity the later event names. A substitution so replaced answers the
    identities the latest substitutions give the member; any other replaced
    event is dropped.

    ``revisit`` sets aside the decisions recorded under the named checkpoints'
    considerations and keeps their identity events (ruling R38): every record's
    substitutions are read from the whole history, and a record naming a
    revisited checkpoint, or counting only through one, keeps its substitutions
    alone.
    """
    history = _History(origin)
    history.selected(source)
    holdings = _Holdings(history, draft)
    continuations = history._continuations
    whole = _records(history, draft, source, frozenset(), holdings, continuations)
    set_aside = frozenset(revisit)
    if not set_aside:
        history.require_arrived()
        return whole
    decided = {
        _record_key(record): record
        for record in _records(
            history, draft, source, set_aside, holdings, continuations
        )
    }
    answer: list[RecordedDisposition] = []
    for record in whole:
        substitutions = tuple(
            event for event in record.disposition.events if event.kind == "substitution"
        )
        kept = decided.pop(_record_key(record), None)
        if kept is None:
            if substitutions:
                answer.append(
                    replace(record, disposition=replace(record.disposition, events=substitutions))
                )
            continue
        decisions = tuple(
            event for event in kept.disposition.events if event.kind != "substitution"
        )
        answer.append(
            replace(kept, disposition=replace(kept.disposition, events=substitutions + decisions))
        )
    for kept in decided.values():
        decisions = tuple(
            event for event in kept.disposition.events if event.kind != "substitution"
        )
        answer.append(replace(kept, disposition=replace(kept.disposition, events=decisions)))
    history.require_arrived()
    return tuple(sorted(answer, key=_record_key))


def _record_key(record: RecordedDisposition) -> tuple[str, str, str, str]:
    return (
        record.disposition.unit.family,
        record.disposition.unit.unit_id,
        record.source,
        record.recorded_in or "",
    )


def _records(
    history: _History,
    draft: OriginDraft,
    source: str,
    set_aside: frozenset[str],
    holdings: _Holdings,
    continuations: _Continuations,
) -> tuple[RecordedDisposition, ...]:
    """The records in force about ``source``'s lineage, under ``set_aside``,
    in the workspace's identities."""
    selected = history.selected(source)
    considered, _ = _propagate(history, _draft_seeds(draft), set_aside=set_aside)
    lineage, _ = _propagate(history, {source: _whole(selected.scope)})
    history.require_arrived()

    records = [
        replace(record, counts=record.counts.intersect(lineage[record.subject]))
        for record in _draft_records(history, draft, considered, set_aside)
        if record.subject in lineage
    ]
    records = [record for record in records if not record.counts.empty]
    order = _Order(history, considered)
    in_force = [
        (record, holdings.translated(record, disposition))
        for record, disposition in _in_force(records, order)
    ]

    #: An event of `in_force`: its index there, and its index in that
    #: disposition's events. Each is indexed under the members of the earlier
    #: checkpoints its own member continues, each under its unit there, so an
    #: earlier event finds the events that may replace it without comparing
    #: every pair.
    continuing: dict[tuple[str, str, str, UnitRef], list[tuple[int, int]]] = {}
    events_on: dict[tuple[str, str], set[str]] = {}
    for record, disposition in in_force:
        for event in disposition.events:
            events_on.setdefault((event.member_family, event.source_ref), set()).add(
                record.subject
            )
    renamed_from: dict[tuple[str, str], set[str]] = {}
    for checkpoint in lineage:
        for entry in history.provenance(checkpoint):
            for entry_disposition in entry.units:
                for entry_event in entry_disposition.events:
                    if entry_event.kind == "substitution" and entry_event.local_ref:
                        renamed_from.setdefault(
                            (entry_event.member_family, entry_event.local_ref), set()
                        ).add(entry_event.source_ref)

    def may_continue_another(subject: str, family: str, member: str) -> bool:
        """Whether another record's event names a member this one could continue:
        its own, or one a substitution anywhere in the lineage renames to it."""
        names = {member}
        frontier = [member]
        while frontier:
            for source in renamed_from.get((family, frontier.pop()), ()):
                if source not in names:
                    names.add(source)
                    frontier.append(source)
        return any(events_on.get((family, name), set()) - {subject} for name in names)

    for index, (record, disposition) in enumerate(in_force):
        for position, event in enumerate(disposition.events):
            if not may_continue_another(record.subject, event.member_family, event.source_ref):
                continue
            continued = continuations.of(
                record.subject, event.member_family, event.source_ref, disposition.unit
            )
            for checkpoint, members in continued.items():
                if checkpoint == record.subject:
                    continue
                for member, member_unit in members:
                    continuing.setdefault(
                        (checkpoint, event.member_family, member, member_unit), []
                    ).append((index, position))

    def replacers(at: tuple[int, int]) -> tuple[tuple[int, int], ...]:
        """The later events that replace the event at ``at``: an event of a
        later record whose checkpoint continues this event's member under the
        member the later event names."""
        record, disposition = in_force[at[0]]
        event = disposition.events[at[1]]
        return tuple(
            (index, position)
            for index, position in continuing.get(
                (record.subject, event.member_family, event.source_ref, disposition.unit),
                (),
            )
            if in_force[index][0] is not record
            and order.later(in_force[index][0], record, disposition.unit)
        )

    latest: dict[tuple[int, int], frozenset[tuple[int, int]]] = {}

    def latest_of(at: tuple[int, int]) -> frozenset[tuple[int, int]]:
        """The events that finally decide the member of the event at ``at``."""
        stack = [at]
        while stack:
            current = stack[-1]
            if current in latest:
                stack.pop()
                continue
            later_ones = replacers(current)
            waiting = [one for one in later_ones if one not in latest]
            if waiting:
                stack.extend(waiting)
                continue
            latest[current] = (
                frozenset({current})
                if not later_ones
                else frozenset().union(*(latest[one] for one in later_ones))
            )
            stack.pop()
        return latest[at]

    recorded: list[RecordedDisposition] = []
    for index, (record, disposition) in enumerate(in_force):
        events: list[IdentityEvent] = []
        for position, event in enumerate(disposition.events):
            deciding = latest_of((index, position))
            if deciding == {(index, position)}:
                events.append(event)
                continue
            answers = [in_force[at[0]][1].events[at[1]] for at in sorted(deciding)]
            if event.kind == "substitution" and all(
                answer.kind == "substitution" for answer in answers
            ):
                events.extend(
                    replace(event, local_ref=local)
                    for local in sorted(
                        {answer.local_ref for answer in answers if answer.local_ref}
                    )
                )
        recorded.append(
            RecordedDisposition(
                source=record.subject,
                recorded_in=record.recorded_in,
                disposition=replace(disposition, events=tuple(dict.fromkeys(events))),
            )
        )
    return tuple(sorted(recorded, key=_record_key))


def lineage_substitutions(
    origin: OriginStore,
    draft: OriginDraft,
    checkpoint: str,
) -> dict[str, tuple[IdentityEvent, ...]]:
    """How ``checkpoint``'s own lineage holds the members of the checkpoints the draft covers.

    By the id of each covered checkpoint C: each member of C that a
    substitution recorded for C names — in an entry of ``checkpoint``'s
    lineage, or among the draft's records `recorded_dispositions` answers for
    ``checkpoint`` — and that ``checkpoint`` holds under another identity, with
    a substitution to each identity ``checkpoint`` holds it under (ruling R36).
    The identities compose along the lineage: an entry of a checkpoint E naming
    C with `C.x → y` says E holds C's `x` as `y`, and ``checkpoint`` holds it as
    E's `y` is held there. Only a member of a contribution unit the draft covers
    C for is answered. The answer is the same whatever a Revisit sets aside:
    identity events stay through one (ruling R38).
    """
    answer = _HeldIdentities(_History(origin), draft, checkpoint)
    answer._history.require_arrived()
    return answer.lineage


def held_identities(
    origin: OriginStore,
    draft: OriginDraft,
    checkpoint: str,
) -> HeldIdentities:
    """How ``checkpoint``'s side and the workspace hold the members of the
    checkpoints the draft covers in ``checkpoint``'s lineage, which
    § Default treatment aligns that side by.

    A member's `Holding` has the identities ``checkpoint`` holds it under,
    composed along its lineage as `lineage_substitutions` composes them, and
    those the workspace holds it under: the identities the records
    `recorded_dispositions` answers for ``checkpoint`` give it where they
    substitute it, and otherwise as the draft's history holds it through the
    records naming its checkpoint (`_Holdings`), a member nothing renames held
    as itself on both. `named` holds every member a substitution names, in an
    entry of ``checkpoint``'s lineage or a record, where the draft covers its
    checkpoint for its unit; `held` answers any member under its unit, `None`
    where the draft does not cover it or ``checkpoint``'s lineage does not carry
    it.
    """
    answer = _HeldIdentities(_History(origin), draft, checkpoint)
    answer._history.require_arrived()
    return answer


def held_identities_for(
    origin: OriginStore,
    draft: OriginDraft,
    checkpoints: Sequence[str],
) -> dict[str, HeldIdentities]:
    """`held_identities` for each of ``checkpoints``, once each, by checkpoint
    id, built in the order given.

    Every manifest these answers read, as they are built and at any later
    question, is a checkpoint asked about, the draft's base or a pending
    source, or a source an entry of such a manifest names, and so on. Where
    every one of them can be read, the answers are built over one reading of
    the history that holds them all, which is asked for no other, so no answer
    depends on which answer read first, and a walk or a continuation one answer
    made is kept for the next. Where one cannot, each answer is built as
    `held_identities` builds it, over a reading of its own.
    """
    asked = tuple(dict.fromkeys(checkpoints))
    if not asked:
        return {}
    reads = _whole_reading(origin, draft, asked)
    if reads is None:
        return {checkpoint: held_identities(origin, draft, checkpoint) for checkpoint in asked}
    history = _History(origin)
    history._reads.update(reads)
    answers = {checkpoint: _HeldIdentities(history, draft, checkpoint) for checkpoint in asked}
    history.require_arrived()
    return answers


def _whole_reading(
    origin: OriginStore, draft: OriginDraft, checkpoints: Sequence[str]
) -> dict[str, _Read] | None:
    """Every manifest the answers for ``checkpoints`` can read, each read once:
    those checkpoints, the draft's base and pending sources, and every source
    an entry of a manifest read names, until nothing new is named. None where
    one of them cannot be read, whatever the reason."""
    seeds = list(checkpoints)
    if draft.base_checkpoint:
        seeds.append(draft.base_checkpoint)
    seeds.extend(pending.source_checkpoint for pending in draft.pending_sources)
    reads: dict[str, _Read] = {}
    try:
        origin_id = origin.identity().origin_id
        waiting = deque(dict.fromkeys(seeds))
        while waiting:
            checkpoint = waiting.popleft()
            if checkpoint in reads:
                continue
            read = _read_manifest(origin, checkpoint, origin_id)
            reads[checkpoint] = read
            waiting.extend(entry.source for entry in read.provenance if entry.source not in reads)
    except Exception:
        return None
    return reads


class _HeldIdentities:
    """`held_identities`' answer for one checkpoint, composed once.

    The side's holdings and `lineage`, `lineage_substitutions`' answer, are read
    when the answer is built; the workspace's holding of a member is composed at
    the first question asking for it and kept. Each question ends by its
    reading's arrival check, whether what it answers was composed then or kept,
    so a manifest that has not arrived refuses the question that reads it and
    every later question of the answer.
    """

    def __init__(
        self, history: _History, draft: OriginDraft, checkpoint: str,
        *, set_aside: frozenset[str] = frozenset(),
    ) -> None:
        self._history, self._draft, self._checkpoint = history, draft, checkpoint
        self._before: dict[str, _HeldIdentities] = {}
        selected = history.selected(checkpoint)
        self._considered, _ = _propagate(
            history, _draft_seeds(draft), set_aside=set_aside
        )
        self._carried, _ = _propagate(history, {checkpoint: _whole(selected.scope)})
        self._continuations = history._continuations
        history.require_arrived()
        self._renamed, substituted = _held_renames(history, checkpoint, self._carried)
        self._holdings = _Holdings(history, draft, set_aside=set_aside)
        records = _records(
            history, draft, checkpoint, set_aside, self._holdings, self._continuations
        )
        #: Every member a substitution names, in an entry of the lineage or a
        #: record, by its checkpoint, and the unit it lies under there.
        named: dict[str, set[_Member]] = {
            source: set(members) for source, members in substituted.items()
        }
        units: dict[tuple[str, str, str], UnitRef] = {
            (source, *member): unit
            for source, members in substituted.items()
            for member, unit in members.items()
        }
        #: The identities the records' substitutions answer for each member, by
        #: its checkpoint, family and identity.
        self._recorded: dict[tuple[str, str, str], set[str]] = {}
        self._effective_events: dict[tuple[str, str, str, UnitRef], set[str]] = {}
        for record in records:
            for event in record.disposition.events:
                if event.kind == "substitution" and event.local_ref:
                    self._effective_events.setdefault((record.source, event.member_family, event.source_ref,
                                                        record.disposition.unit), set()).add(event.local_ref)
        self._set_aside = set_aside
        #: The members the workspace's own records substitute by name: an
        #: authored event of a pending row, or of an entry along the draft's
        #: adopted chain, about that member of that source.
        self._decided: set[tuple[str, str, str]] = set()
        authored = [(row.source_checkpoint, row.units) for row in draft.pending_sources]
        adopted = deque([draft.base_checkpoint] if draft.base_checkpoint else [])
        seen: set[str] = set()
        while adopted:
            recorder = adopted.popleft()
            if recorder in seen:
                continue
            seen.add(recorder)
            for entry in history.provenance(recorder):
                authored.append((entry.source, entry.units))
                if entry.order == 0 or entry.adopted_scope is not None:
                    adopted.append(entry.source)
        for source, dispositions in authored:
            if source in set_aside:
                continue
            for disposition in dispositions:
                for event in disposition.events:
                    if event.kind == "substitution" and event.local_ref:
                        self._decided.add((source, event.member_family, event.source_ref))
        for record in records:
            for event in record.disposition.events:
                if event.kind != "substitution":
                    continue
                key = (record.source, event.member_family, event.source_ref)
                named.setdefault(record.source, set()).add(key[1:])
                units.setdefault(key, record.disposition.unit)
                if event.local_ref:
                    self._recorded.setdefault(key, set()).add(event.local_ref)
        #: Every member a substitution names, with the unit it lies under, where
        #: the draft covers its checkpoint for that unit.
        self._named_units: dict[tuple[str, str, str], UnitRef] = {}
        lineage: dict[str, tuple[IdentityEvent, ...]] = {}
        for source, members in sorted(named.items()):
            coverage = self._considered.get(source)
            if coverage is None:
                continue
            renamed = self._renamed.get(source, {})
            events: list[IdentityEvent] = []
            for family, member in sorted(members):
                key = (source, family, member)
                unit = (
                    renamed[(family, member)][0]
                    if (family, member) in renamed
                    else units.get(key)
                )
                if unit is None or not coverage.covers(unit):
                    continue
                self._named_units[key] = unit
                if (family, member) in renamed:
                    events.extend(
                        IdentityEvent(
                            kind="substitution",
                            member_family=family,
                            source_ref=member,
                            local_ref=identity,
                        )
                        for identity in sorted(renamed[(family, member)][1])
                    )
            if events:
                lineage[source] = tuple(events)
        self.lineage = lineage
        self._answers: dict[tuple[str, str, str], Holding] = {}
        self._named: dict[tuple[str, str, str], Holding] | None = None

    @property
    def named(self) -> Mapping[tuple[str, str, str], Holding]:
        if self._named is None:
            self._named = {
                key: self._holding(key, unit) for key, unit in self._named_units.items()
            }
        self._history.require_arrived()
        return self._named

    def held(self, source: str, family: str, member: str, unit: UnitRef) -> Holding | None:
        key = (source, family, member)
        if key in self._named_units:
            answer: Holding | None = self.named[key]
        else:
            considered = self._considered.get(source)
            carried = self._carried.get(source)
            answer = (
                None
                if considered is None
                or carried is None
                or not considered.covers(unit)
                or not carried.covers(unit)
                else self._holding(key, unit)
            )
        self._history.require_arrived()
        return answer

    def before_consideration(self, source: str) -> HeldIdentities:
        """The auxiliary ancestry holdings used to reopen an earlier decision.

        A pending row supplies its chronology; every pending consideration is
        later than a published one. This view sets aside the selected
        consideration's events, unlike an ordinary Revisit's current holdings.
        The view's reading keeps this answer's (`_History.before_consideration`),
        so the view refuses where this answer does; it is kept for the next
        call only once its own check has passed.
        """
        view = self._before.get(source)
        if view is None:
            selected = next(
                (row for row in self._draft.pending_sources if row.source_checkpoint == source),
                None,
            )
            earlier = tuple(
                row for row in self._draft.pending_sources
                if selected is not None and row.consideration_seq < selected.consideration_seq
            )
            view = _HeldIdentities(
                self._history.before_consideration(source, self._considered),
                replace(self._draft, pending_sources=earlier), self._checkpoint,
                set_aside=(frozenset({source}) if selected is not None
                           and source != self._draft.base_checkpoint else frozenset()),
            )
            view._history.require_arrived()
            self._before[source] = view
            return view
        view._history.require_arrived()
        return view

    def _holding(self, key: tuple[str, str, str], unit: UnitRef) -> Holding:
        if key not in self._answers:
            source, family, member = key
            side = self._renamed.get(source, {}).get((family, member))
            recorded = self._recorded.get(key)
            workspace = (frozenset(recorded) if recorded
                         else self._holdings.held(source, family, member, unit))
            sides = side[1] if side else frozenset({member})
            routes = self._base_routes(source, family, member, unit, sides, workspace)
            # A holding composed through other sources' records yields to the
            # base's own path for the identity the side keeps unchanged; an
            # authored event about this very member is the workspace's decision.
            if (routes is None and key not in self._decided and source != self._draft.base_checkpoint
                    and member in sides and member not in workspace):
                if not hasattr(self, "_base_renamed"):
                    base = self._draft.base_checkpoint
                    self._base_renamed = (_held_renames(
                        self._history, base, _propagate(self._history, {base: _whole(self._draft.base_scope)})[0],
                    )[0] if base is not None else {})
                own = self._base_renamed.get(source, {}).get((family, member))
                if own is not None and member in own[1]:
                    routes = frozenset((identity, local) for identity in sides
                                       for local in ({member} if identity == member else workspace))
            self._answers[key] = Holding(
                side=sides,
                workspace=frozenset(local for _, local in routes) if routes is not None else workspace,
                routes=routes,
            )
        return self._answers[key]

    def _base_routes(
        self, source: str, family: str, member: str, unit: UnitRef,
        sides: frozenset[str], workspace: frozenset[str],
    ) -> frozenset[tuple[str, str]] | None:
        """Compose a base only along the particular incoming renamed path.

        Another branch retaining the original identity keeps the base's own
        destination, even when both branches occur in one incoming snapshot.
        Concrete-copy translation continues to use the authored holdings.
        """
        if source != self._draft.base_checkpoint or source in self._set_aside:
            return None
        if not hasattr(self, "_pending_paths"):
            self._pending_paths = {}
            for pending in self._draft.pending_sources:
                if pending.source_checkpoint in self._set_aside:
                    continue
                for disposition in pending.units:
                    if not _pending_coverage(pending).covers(disposition.unit):
                        continue
                    for event in disposition.events:
                        if event.kind != "substitution" or not event.local_ref:
                            continue
                        renamed = self._continuations.renamed(
                            pending.source_checkpoint, event.member_family, event.source_ref, disposition.unit,
                        )
                        for older_member, older_unit in renamed.get(source, ()):
                            self._pending_paths.setdefault((event.member_family, older_member, older_unit), []).append(
                                (pending, disposition, event)
                            )
        candidates = self._pending_paths.get((family, member, unit), [])
        if not candidates:
            return None
        routes = set()
        changed = False
        for identity in sides:
            side_unit = target_unit(
                IdentityEvent("substitution", family, member, local_ref=identity),
                UnitDisposition(unit, "retained"),
            )
            path = self._continuations.of(self._checkpoint, family, identity, side_unit)
            applicable = [candidate for candidate in candidates
                          if (candidate[2].source_ref, candidate[1].unit)
                          in path.get(candidate[0].source_checkpoint, ())]
            latest = [candidate for candidate in applicable if not any(
                other[0].consideration_seq > candidate[0].consideration_seq
                and (candidate[2].source_ref, candidate[1].unit) in self._continuations.of(
                    other[0].source_checkpoint, family, other[2].source_ref, other[1].unit,
                ).get(candidate[0].source_checkpoint, ())
                for other in applicable
            )]
            destinations = set()
            for pending, disposition, event in latest:
                effective = self._effective_events.get((pending.source_checkpoint, family,
                                                       event.source_ref, disposition.unit), ())
                destinations.update(effective)
            if destinations:
                changed = True
                routes.update((identity, local) for local in destinations)
            else:
                routes.update((identity, local) for local in workspace)
        return frozenset(routes) if changed else None


#: A member of a checkpoint's units, by its family and identity.
_Member = tuple[str, str]


def target_unit(event: IdentityEvent, disposition: UnitDisposition) -> UnitRef:
    """The contribution unit the member a substitution names as its target lies
    under in the substitution's recorder.

    The substitution lies under its source's unit, `disposition.unit`. The
    target's own unit is read from the target's identity where that names it: a
    file family's `project`-anchored file is its own, a `working_dir`-anchored
    one its Goal's, and a `paper_dir`-anchored one the anchor's paper in the
    source's literature family; a record directory's path and an import's
    identity are their own. An import's root, and a file placed inside it, lie
    under the import the same disposition substitutes the source's import to,
    and a file placed inside a record directory under the path the disposition
    renames the source's directory to, each where the disposition does.
    Elsewhere the source's unit stands in, a node's and a Stage's Goal among
    them.
    """
    family, target = event.member_family, str(event.local_ref)
    shape = SHAPE_BY_FAMILY.get(family)
    if shape == "file":
        anchor = _anchor_of(target)
        if anchor is not None:
            if anchor.kind == "project":
                return UnitRef(family, target)
            if anchor.kind == "working_dir":
                return UnitRef("goal", str(anchor.target))
            return UnitRef(disposition.unit.family, str(anchor.paper))
    elif shape == "directory":
        own = (
            is_import_id(target)
            if family == "imported_material"
            else _anchor_of(target) is None
        )
        if own:
            return UnitRef(family, target)
        source_unit_id = disposition.unit.unit_id
        for other in disposition.events:
            if (
                other.kind == "substitution"
                and other.member_family == family
                and other.source_ref == source_unit_id
                and other.local_ref
            ):
                return UnitRef(family, other.local_ref)
    return disposition.unit


@functools.lru_cache(maxsize=65536)
def _anchor_of(identity: str) -> FileAnchor | None:
    """The anchor a file's unit id names, or None for an identity that is not
    one: a directory's path."""
    try:
        anchor, _ = parse_file_unit_id(identity)
    except ValidationError:
        return None
    return anchor


def _held_renames(
    history: _History,
    checkpoint: str,
    lineage: Mapping[str, _Coverage],
) -> tuple[
    dict[str, dict[_Member, tuple[UnitRef, frozenset[str]]]],
    dict[str, dict[_Member, UnitRef]],
]:
    """For each checkpoint in the lineage, the members ``checkpoint`` holds renamed.

    Each member maps to its contribution unit and the identities ``checkpoint``
    holds it under, one per path carrying it; a member every path carries under
    its own identity is left out. A checkpoint is read once every checkpoint in
    the lineage naming it has been, so a rename between them composes. The
    second answer is, for each checkpoint, the members an entry naming it
    substitutes, each with its unit, whether or not ``checkpoint`` holds it
    renamed: those a rename is recorded for, where the first answer's other
    members are carried down only to compose them.
    """
    into: dict[str, list[tuple[str, ProvenanceEntry, _Coverage]]] = {
        checkpoint_id: [] for checkpoint_id in lineage
    }
    for recorder, coverage in lineage.items():
        for entry in history.provenance(recorder):
            passed = coverage.through(entry)
            if not passed.empty and entry.source in into:
                into[entry.source].append((recorder, entry, passed))
    waiting = {checkpoint_id: len(edges) for checkpoint_id, edges in into.items()}
    naming: dict[str, list[str]] = {checkpoint_id: [] for checkpoint_id in lineage}
    for source, edges in into.items():
        for recorder, _, _ in edges:
            naming[recorder].append(source)

    held: dict[str, dict[_Member, tuple[UnitRef, frozenset[str]]]] = {}
    named: dict[str, dict[_Member, UnitRef]] = {}
    ready = deque(checkpoint_id for checkpoint_id, count in waiting.items() if count == 0)
    while ready:
        current = ready.popleft()
        held[current], substituted = _renames_through(into[current], held)
        if substituted:
            named[current] = substituted
        for source in naming[current]:
            waiting[source] -= 1
            if waiting[source] == 0:
                ready.append(source)
    # Resolve the selected lineage once, only for members whose distinct local
    # considerations overlap. Raw inverse edges and concrete copy IDs remain
    # in the manifest and the continuation reader.
    ordered = set().union(*(history.ordered_members(recorder) for recorder in lineage))
    if ordered:
        selected = history.selected(checkpoint)
        workspace = OriginDraft(origin_id=history._origin_id, base_checkpoint=checkpoint,
                                base_scope=selected.scope)
        active = _records(history, workspace, checkpoint, frozenset(),
                          _Holdings(history, workspace), history._continuations)
        destinations: dict[tuple[str, str, str, UnitRef], set[str]] = {}
        for record in active:
            for event in record.disposition.events:
                key = (record.source, event.member_family, event.source_ref, record.disposition.unit)
                if key in ordered and event.kind == "substitution" and event.local_ref:
                    destinations.setdefault(key, set()).add(event.local_ref)
        for source, family, member, unit in ordered:
            if source not in held:
                continue
            key = (source, family, member, unit)
            old = held[source].get((family, member))
            locals_ = destinations.get(key, set()).copy()
            if old is not None and member in old[1]:
                locals_.add(member)
            if locals_ and locals_ != {member}:
                held[source][(family, member)] = (unit, frozenset(locals_))
            else:
                held[source].pop((family, member), None)
    return held, named


def _renames_through(
    edges: Sequence[tuple[str, ProvenanceEntry, _Coverage]],
    held: Mapping[str, Mapping[_Member, tuple[UnitRef, frozenset[str]]]],
) -> tuple[dict[_Member, tuple[UnitRef, frozenset[str]]], dict[_Member, UnitRef]]:
    """One checkpoint's renamed members, from every entry in the lineage naming
    it, and the members those entries substitute, each with its unit.

    An entry's substitution `x → y` says its recorder holds the member as `y`;
    a member it lists no substitution for, and that is not one's target, it
    holds under the member's own identity. Where the recorder's own `y` is held
    renamed further on, the member is held as that.
    """
    readings: list[tuple[str, _Coverage, dict[_Member, tuple[UnitRef, frozenset[str]]], set[_Member]]] = []
    for recorder, entry, passed in edges:
        substituted: dict[_Member, tuple[UnitRef, frozenset[str]]] = {}
        for disposition in entry.units:
            if not passed.covers(disposition.unit):
                continue
            for event in disposition.events:
                if event.kind == "substitution" and event.local_ref:
                    substituted[(event.member_family, event.source_ref)] = (
                        disposition.unit,
                        frozenset({event.local_ref}),
                    )
        targets = {(family, local) for (family, _), (_, locals_) in substituted.items() for local in locals_}
        readings.append((recorder, passed, substituted, targets))

    members: dict[_Member, UnitRef] = {}
    for recorder, passed, substituted, targets in readings:
        for member, (unit, _) in substituted.items():
            members.setdefault(member, unit)
        for member, (unit, _) in held.get(recorder, {}).items():
            if member not in substituted and member not in targets and passed.covers(unit):
                members.setdefault(member, unit)

    renamed: dict[_Member, tuple[UnitRef, frozenset[str]]] = {}
    for member, unit in members.items():
        family, own = member
        identities: set[str] = set()
        for recorder, passed, substituted, targets in readings:
            if member in substituted:
                for local in substituted[member][1]:
                    found = held.get(recorder, {}).get((family, local))
                    identities.update(found[1] if found else (local,))
            elif member not in targets and passed.covers(unit):
                found = held.get(recorder, {}).get(member)
                identities.update(found[1] if found else (own,))
        if identities and identities != {own}:
            renamed[member] = (unit, frozenset(identities))
    substituted_here: dict[_Member, UnitRef] = {}
    for _, _, substituted, _ in readings:
        for member, (unit, _) in substituted.items():
            substituted_here.setdefault(member, unit)
    return renamed, substituted_here


#: A record's rank in the order of records: a pending row is later than the
#: draft's base, and the base than every published record.
_PUBLISHED, _BASE, _PENDING = 0, 1, 2


@dataclass(frozen=True)
class _Record:
    """One record of what was decided about a checkpoint's units.

    `counts` is the coverage the record's dispositions count within, and the
    record decides the units it lists within it; the draft's base decides every
    unit within it, as the base holds them.
    """

    subject: str
    recorded_in: str | None
    units: tuple[UnitDisposition, ...]
    counts: _Coverage
    rank: int = _PUBLISHED
    consideration_seq: int = 0

    def decides(self, unit: UnitRef) -> bool:
        return self.counts.covers(unit) and (
            self.rank == _BASE
            or any(disposition.unit == unit for disposition in self.units)
        )

    @functools.cached_property
    def targets(self) -> frozenset[tuple[str, str, UnitRef]]:
        """The members this record's substitutions make their targets, each by
        its family and identity and the unit it lies under, from the
        dispositions the record counts."""
        return frozenset(
            (event.member_family, str(event.local_ref), target_unit(event, disposition))
            for disposition in self.units
            if self.counts.covers(disposition.unit)
            for event in disposition.events
            if event.kind == "substitution" and event.local_ref
        )


def _draft_records(
    history: _History,
    draft: OriginDraft,
    considered: Mapping[str, _Coverage],
    set_aside: frozenset[str],
) -> list[_Record]:
    """Every record the draft's history holds: its base, its pending rows, and
    the provenance entries of the checkpoints it covers, each with the coverage
    the draft passes to the checkpoint it names."""
    records: list[_Record] = []
    base = draft.base_checkpoint
    if base and base not in set_aside:
        records.append(
            _Record(
                subject=base,
                recorded_in=None,
                units=(),
                counts=_whole(draft.base_scope),
                rank=_BASE,
            )
        )
    for pending in draft.pending_sources:
        if pending.source_checkpoint in set_aside:
            continue
        records.append(
            _Record(
                subject=pending.source_checkpoint,
                recorded_in=None,
                units=pending.units,
                counts=_pending_coverage(pending),
                rank=_PENDING,
                consideration_seq=pending.consideration_seq,
            )
        )
    for recorder in sorted(considered):
        for entry in history.provenance(recorder):
            if entry.source in set_aside:
                continue
            counts = considered[recorder].through(entry)
            if not counts.empty:
                records.append(
                    _Record(
                        subject=entry.source,
                        recorded_in=recorder,
                        units=entry.units,
                        counts=counts,
                        consideration_seq=entry.order,
                    )
                )
    return records


class _Order:
    """Which of two records of one checkpoint's unit was recorded later.

    A pending row is later than the draft's base and every published record,
    and than a pending row with a smaller consideration sequence (ruling R46);
    the base is later than every published record; and a published record is
    later than another whose recorder its own recorder's lineage carries the
    unit from.
    """

    def __init__(self, history: _History, considered: Mapping[str, _Coverage]) -> None:
        self._history = history
        self._considered = considered
        self._descends: dict[str, Mapping[str, _Coverage]] = {}

    def later(self, first: _Record, second: _Record, unit: UnitRef) -> bool:
        if first.rank != second.rank:
            return first.rank > second.rank
        if first.rank == _PENDING:
            return first.consideration_seq > second.consideration_seq
        if first.rank == _BASE:
            return False
        if first.recorded_in == second.recorded_in:
            return first.consideration_seq > second.consideration_seq
        recorder = str(first.recorded_in)
        if recorder not in self._descends:
            self._descends[recorder] = _propagate(
                self._history, {recorder: self._considered[recorder]}
            )[1]
        return (
            self._descends[recorder].get(str(second.recorded_in), _NOTHING).covers(unit)
        )


def _in_force(
    records: Sequence[_Record], order: _Order
) -> list[tuple[_Record, UnitDisposition]]:
    """Each record's dispositions that no later record of its checkpoint replaces."""
    by_subject: dict[str, list[_Record]] = {}
    for record in records:
        by_subject.setdefault(record.subject, []).append(record)
    return [
        (record, disposition)
        for record in records
        for disposition in record.units
        if record.counts.covers(disposition.unit)
        and not any(
            other is not record
            and other.decides(disposition.unit)
            and order.later(other, record, disposition.unit)
            for other in by_subject[record.subject]
        )
    ]


class _Holdings:
    """How the workspace holds the members of the checkpoints its draft covers.

    A pending row and the draft's base are in the workspace's identities, and an
    entry of a checkpoint R in R's. The workspace holds a member of E as the
    records naming E hold it, each read through its recorder in turn: a record
    that decides the member's unit holds a member it substitutes under the
    substitution's identity, and every other member it does not make a
    substitution's target under the member's own identity; where no record
    decides the unit, each record carrying it holds the member under its own
    identity. A member is read under its unit throughout, and a substitution's
    target under the target's own (`target_unit`), so a record decides a
    target, and a substitution targets a member, under that unit. A member of
    the draft's own records is held as it stands, and a member nothing names is
    held as itself. So the draft's history composes
    through its recorders into the workspace's identities as a checkpoint's
    lineage composes into its own, except that a record deciding a unit is
    preferred over the records that only carry it, where a lineage counts every
    entry carrying the unit. The whole history is read: a Revisit sets
    decisions aside, never identity (ruling R38).

    Answers are computed on demand, one member at a time, and kept for the
    question.
    """

    def __init__(
        self, history: _History, draft: OriginDraft,
        *, set_aside: frozenset[str] = frozenset(),
    ) -> None:
        considered, _ = _propagate(
            history, _draft_seeds(draft), set_aside=set_aside
        )
        self._order = _Order(history, considered)
        self._by_subject: dict[str, list[_Record]] = {}
        records = _draft_records(history, draft, considered, set_aside)
        for record in records:
            self._by_subject.setdefault(record.subject, []).append(record)
        #: The checkpoints whose records substitute each member or make it a
        #: substitution's target, and each checkpoint's place in a top-down
        #: order of the history: a checkpoint's descendants come before it.
        self._named_in: dict[tuple[str, str], set[str]] = {}
        for record in records:
            for disposition in record.units:
                for event in disposition.events:
                    if event.kind == "substitution" and event.local_ref:
                        for named in (event.source_ref, event.local_ref):
                            self._named_in.setdefault(
                                (event.member_family, named), set()
                            ).add(record.subject)
        self._rank = _top_down(records)
        self._deciding: dict[
            tuple[str, UnitRef], list[tuple[_Record, UnitDisposition | None]]
        ] = {}
        self._held: dict[tuple[str, str, str, UnitRef], frozenset[str]] = {}

    def translated(
        self, record: _Record, disposition: UnitDisposition
    ) -> UnitDisposition:
        """``disposition`` with its substitutions in the workspace's identities."""
        if record.recorded_in is None or not any(
            event.kind == "substitution" and event.local_ref
            for event in disposition.events
        ):
            return disposition
        events: list[IdentityEvent] = []
        for event in disposition.events:
            if event.kind != "substitution" or not event.local_ref:
                events.append(event)
                continue
            events.extend(
                replace(event, local_ref=local)
                for local in sorted(
                    self.held(
                        record.recorded_in,
                        event.member_family,
                        event.local_ref,
                        target_unit(event, disposition),
                    )
                )
            )
        return replace(disposition, events=tuple(events))

    def held(
        self, checkpoint: str, family: str, member: str, unit: UnitRef
    ) -> frozenset[str]:
        """The identities the workspace holds ``checkpoint``'s member under."""
        wanted = (checkpoint, family, member, unit)
        stack = [wanted]
        while stack:
            current = stack[-1]
            if current in self._held:
                stack.pop()
                continue
            if self._unnamed_above(*current[:3]):
                self._held[current] = frozenset({current[2]})
                stack.pop()
                continue
            routes = self._routes(*current)
            waiting = [
                route
                for route in routes
                if route[0] is not None and route not in self._held
            ]
            if waiting:
                stack.extend(waiting)
                continue
            identities: set[str] = set()
            for route in routes:
                identities.update({route[2]} if route[0] is None else self._held[route])
            self._held[current] = frozenset(identities or {current[2]})
            stack.pop()
        return self._held[wanted]

    def _unnamed_above(self, checkpoint: str, family: str, member: str) -> bool:
        """Whether no record naming ``checkpoint`` or a descendant of it names
        the member: then every route holds it under its own identity. A
        descendant comes before ``checkpoint`` in the top-down order, so a
        naming checkpoint that comes after it cannot be one."""
        place = self._rank.get(checkpoint)
        return place is not None and all(
            self._rank.get(named, -1) > place
            for named in self._named_in.get((family, member), ())
        )

    def _routes(
        self, checkpoint: str, family: str, member: str, unit: UnitRef
    ) -> list[tuple[str | None, str, str, UnitRef]]:
        """Each record naming ``checkpoint`` that holds the member, as its
        recorder (None for the draft's own), the recorder's identity for it, and
        the unit that identity lies under: a substitution's target under its
        own unit."""
        deciding = self._deciding_records(checkpoint, unit)
        routes: list[tuple[str | None, str, str, UnitRef]] = []
        if deciding:
            for record, disposition in deciding:
                substitution = next(
                    (
                        event
                        for event in (disposition.events if disposition else ())
                        if event.kind == "substitution"
                        and event.local_ref
                        and event.member_family == family
                        and event.source_ref == member
                    ),
                    None,
                )
                if disposition is not None and substitution is not None:
                    routes.append(
                        (
                            record.recorded_in,
                            family,
                            str(substitution.local_ref),
                            target_unit(substitution, disposition),
                        )
                    )
                elif (family, member, unit) not in record.targets:
                    routes.append((record.recorded_in, family, member, unit))
            return routes
        return [
            (record.recorded_in, family, member, unit)
            for record in self._by_subject.get(checkpoint, ())
            if record.counts.covers(unit)
        ]

    def _deciding_records(
        self, checkpoint: str, unit: UnitRef
    ) -> list[tuple[_Record, UnitDisposition | None]]:
        """The records naming ``checkpoint`` that decide ``unit`` and that no
        later such record replaces, each with its disposition of the unit; the
        draft's base decides every unit of its own with none."""
        key = (checkpoint, unit)
        if key not in self._deciding:
            deciding = [
                record
                for record in self._by_subject.get(checkpoint, ())
                if record.decides(unit)
            ]
            self._deciding[key] = [
                (
                    record,
                    next(
                        (
                            disposition
                            for disposition in record.units
                            if disposition.unit == unit
                        ),
                        None,
                    ),
                )
                for record in deciding
                if not any(
                    other is not record and self._order.later(other, record, unit)
                    for other in deciding
                )
            ]
        return self._deciding[key]


def _top_down(records: Sequence[_Record]) -> dict[str, int]:
    """Each checkpoint the records name or are recorded in, by its place in an
    order where every recorder comes before the checkpoint its entry names and
    the draft's own records' checkpoints come first."""
    names: dict[str, set[str]] = {}
    waiting: dict[str, int] = {}
    for record in records:
        waiting.setdefault(record.subject, 0)
        if record.recorded_in is not None:
            waiting.setdefault(record.recorded_in, 0)
            if record.subject not in names.setdefault(record.recorded_in, set()):
                names[record.recorded_in].add(record.subject)
                waiting[record.subject] += 1
    ready = deque(sorted(checkpoint for checkpoint, count in waiting.items() if count == 0))
    rank: dict[str, int] = {}
    while ready:
        current = ready.popleft()
        rank[current] = len(rank)
        for named in sorted(names.get(current, ())):
            waiting[named] -= 1
            if waiting[named] == 0:
                ready.append(named)
    return rank


class _Continuations:
    """Which members of the checkpoints in a checkpoint's lineage its members
    continue, read back along the lineage one member at a time, as
    `_held_renames` composes it forward (ruling R36)."""

    def __init__(self, history: _History) -> None:
        self._history = history
        self._of: dict[
            tuple[str, str, str, UnitRef], dict[str, frozenset[tuple[str, UnitRef]]]
        ] = {}
        self._renamed: dict[
            tuple[str, str, str, UnitRef], dict[str, frozenset[tuple[str, UnitRef]]]
        ] = {}
        #: Each entry's substitutions, by its checkpoint and its place in that
        #: checkpoint's provenance: the members they substitute, each under its
        #: unit, and by each target the sources it is substituted from, each
        #: source with its unit and the target with the unit it lies under.
        self._indexed: dict[
            tuple[str, int],
            tuple[
                frozenset[tuple[str, str, UnitRef]],
                dict[tuple[str, str], tuple[tuple[str, UnitRef, UnitRef], ...]],
            ],
        ] = {}

    def of(
        self, checkpoint: str, family: str, member: str, unit: UnitRef
    ) -> dict[str, frozenset[tuple[str, UnitRef]]]:
        """By each checkpoint ``checkpoint`` carries the member from, the members
        of it that ``checkpoint``'s member continues, each with its unit there: a
        substitution's source, under the substitution's unit, where an entry
        names the member under its unit as the substitution's target, and the
        member itself where the entry neither substitutes it nor makes it a
        target. An entry carries a member where it passes on a coverage of the
        member's unit there alone."""
        key = (checkpoint, family, member, unit)
        if key in self._of:
            return self._of[key]
        found: dict[str, set[tuple[str, UnitRef]]] = {checkpoint: {(member, unit)}}
        frontier = [(checkpoint, member, unit)]
        while frontier:
            current, held, held_unit = frontier.pop()
            for place, entry in enumerate(self._history.provenance(current)):
                substituted, targeted = self._index(current, place, entry)
                sources = [
                    (source, source_unit)
                    for source, source_unit, target_unit in targeted.get((family, held), ())
                    if target_unit == held_unit
                ]
                if not sources and (family, held, held_unit) not in substituted:
                    sources.append((held, held_unit))
                for source, source_unit in sources:
                    if not _carries(entry, source_unit):
                        continue
                    there = found.setdefault(entry.source, set())
                    if (source, source_unit) not in there:
                        there.add((source, source_unit))
                        frontier.append((entry.source, source, source_unit))
        self._of[key] = {
            checkpoint_id: frozenset(members) for checkpoint_id, members in found.items()
        }
        return self._of[key]

    def renamed(
        self, checkpoint: str, family: str, member: str, unit: UnitRef,
    ) -> dict[str, frozenset[tuple[str, UnitRef]]]:
        """Raw continuation paths containing an explicit substitution.

        Track each path separately: a renamed sibling does not qualify an
        unrenamed carry of the same ancestor.
        """
        key = (checkpoint, family, member, unit)
        if key in self._renamed:
            return self._renamed[key]
        found: dict[str, set[tuple[str, UnitRef]]] = {}
        frontier = [(checkpoint, member, unit, False)]
        seen = set(frontier)
        while frontier:
            current, held, held_unit, changed = frontier.pop()
            for place, entry in enumerate(self._history.provenance(current)):
                substituted, targeted = self._index(current, place, entry)
                sources = [(source, source_unit, True)
                           for source, source_unit, target in targeted.get((family, held), ())
                           if target == held_unit]
                if not sources and (family, held, held_unit) not in substituted:
                    sources.append((held, held_unit, changed))
                for source, source_unit, renamed in sources:
                    if not _carries(entry, source_unit):
                        continue
                    if renamed:
                        found.setdefault(entry.source, set()).add((source, source_unit))
                    next_ = (entry.source, source, source_unit, renamed)
                    if next_ not in seen:
                        seen.add(next_)
                        frontier.append(next_)
        self._renamed[key] = {source: frozenset(members) for source, members in found.items()}
        return self._renamed[key]

    def _index(
        self, checkpoint: str, place: int, entry: ProvenanceEntry
    ) -> tuple[
        frozenset[tuple[str, str, UnitRef]],
        dict[tuple[str, str], tuple[tuple[str, UnitRef, UnitRef], ...]],
    ]:
        key = (checkpoint, place)
        if key not in self._indexed:
            substituted: set[tuple[str, str, UnitRef]] = set()
            targeted: dict[tuple[str, str], list[tuple[str, UnitRef, UnitRef]]] = {}
            for disposition in entry.units:
                for event in disposition.events:
                    if event.kind != "substitution" or not event.local_ref:
                        continue
                    substituted.add((event.member_family, event.source_ref, disposition.unit))
                    targeted.setdefault((event.member_family, event.local_ref), []).append(
                        (event.source_ref, disposition.unit, target_unit(event, disposition))
                    )
            self._indexed[key] = (
                frozenset(substituted),
                {target: tuple(sources) for target, sources in targeted.items()},
            )
        return self._indexed[key]


# --- coverage ---------------------------------------------------------------


@dataclass(frozen=True)
class _Coverage:
    """Material a history covers from one checkpoint.

    `whole` is `None` when nothing is covered whole, and otherwise the optional
    scope keys covered whole beside the research state, which every whole
    coverage includes. `units` holds the contribution units covered one by one
    beyond `whole`.
    """

    whole: frozenset[str] | None = None
    units: frozenset[UnitRef] = frozenset()

    @property
    def empty(self) -> bool:
        return self.whole is None and not self.units

    def covers(self, unit: UnitRef) -> bool:
        return (
            self.whole is not None and _within(unit, self.whole)
        ) or unit in self.units

    def union(self, other: _Coverage) -> _Coverage:
        if self.whole is None and other.whole is None:
            whole = None
        else:
            whole = (self.whole or frozenset()) | (other.whole or frozenset())
        return _coverage(whole, self.units | other.units)

    def intersect(self, other: _Coverage) -> _Coverage:
        whole = (
            self.whole & other.whole
            if self.whole is not None and other.whole is not None
            else None
        )
        units = {
            unit
            for unit in self.units | other.units
            if self.covers(unit) and other.covers(unit)
        }
        return _coverage(whole, units)

    def through(self, entry: ProvenanceEntry) -> _Coverage:
        """What of this coverage a provenance entry passes on to its source."""
        if entry.adopted_scope is not None:
            # Coverage roles combine; the authored units still belong to this
            # single edge and govern both roles' concrete member continuations.
            adopted = self.through(ProvenanceEntry(entry.source, "full", entry.adopted_scope))
            considered = self.through(ProvenanceEntry(
                entry.source, entry.considered_kind, entry.considered_scope or (), entry.units,
            ))
            return adopted.union(considered)
        scope = frozenset(entry.scope)
        if entry.kind == "full":
            return _coverage(
                None if self.whole is None else self.whole & scope,
                (unit for unit in self.units if _within(unit, scope)),
            )
        return _coverage(
            None,
            (
                disposition.unit
                for disposition in entry.units
                if self.covers(disposition.unit) and _within(disposition.unit, scope)
            ),
        )


_NOTHING = _Coverage()

#: A question asked of a coverage: does it include this part of the material.
_Predicate = Callable[[_Coverage], bool]


def _coverage(whole: Iterable[str] | None, units: Iterable[UnitRef]) -> _Coverage:
    """A coverage in its one form: no unit listed that `whole` already covers."""
    kept = frozenset(whole) if whole is not None else None
    return _Coverage(
        whole=kept,
        units=frozenset(
            unit for unit in units if kept is None or not _within(unit, kept)
        ),
    )


def _whole(scope: Iterable[str]) -> _Coverage:
    return _coverage(scope, ())


def _within(unit: UnitRef, scope: frozenset[str]) -> bool:
    """Whether a unit lies within a scope: research state always does."""
    key = SCOPE_KEY_BY_FAMILY.get(unit.family)
    return key is None or key in scope


def _carries(entry: ProvenanceEntry, unit: UnitRef) -> bool:
    """Whether ``entry`` passes a coverage of ``unit`` alone on to its source,
    as `_Coverage.through` passes it.

    An entry with an adopted role carries a unit within its adopted scope, and
    otherwise as its considered role does: an entry of its considered kind over
    its considered scope, empty where that is unset, with the entry's units. A
    `full` entry carries a unit within its scope; any other kind is read as
    `units`, carrying a unit it lists that lies within its scope.
    """
    key = SCOPE_KEY_BY_FAMILY.get(unit.family)
    if entry.adopted_scope is not None:
        if key is None or key in entry.adopted_scope:
            return True
        kind, scope = entry.considered_kind, entry.considered_scope or ()
    else:
        kind, scope = entry.kind, entry.scope
    if key is not None and key not in scope:
        return False
    return kind == "full" or any(disposition.unit == unit for disposition in entry.units)


def _pending_coverage(pending: PendingSource) -> _Coverage:
    if pending.kind == "full":
        return _whole(pending.scope)
    scope = frozenset(pending.scope)
    return _coverage(
        None,
        (
            disposition.unit
            for disposition in pending.units
            if _within(disposition.unit, scope)
        ),
    )


def _draft_seeds(draft: OriginDraft) -> dict[str, _Coverage]:
    """What the draft itself covers: its base and its pending sources."""
    seeds: dict[str, _Coverage] = {}
    if draft.base_checkpoint:
        seeds[draft.base_checkpoint] = _whole(draft.base_scope)
    for pending in draft.pending_sources:
        source = pending.source_checkpoint
        seeds[source] = seeds.get(source, _NOTHING).union(_pending_coverage(pending))
    return seeds


def _propagate(
    history: _History,
    seeds: Mapping[str, _Coverage],
    *,
    set_aside: frozenset[str] = frozenset(),
) -> tuple[Mapping[str, _Coverage], Mapping[str, _Coverage]]:
    """`_propagate_walk` of ``seeds`` under ``set_aside``, walked once per
    `_History`: a walk reads that history's manifests alone, and each read is
    written once, so the same seeds, in the same order, under the same
    ``set_aside`` answer what was walked before, as read-only mappings, for
    the reading's life. A `before_consideration` view's reading keeps its own
    walks over its own reads."""
    key = (tuple(seeds.items()), set_aside)
    walked = history._walks.get(key)
    if walked is None:
        total, received = _propagate_walk(history, seeds, set_aside=set_aside)
        walked = (MappingProxyType(total), MappingProxyType(received))
        history._walks[key] = walked
    return walked


def _propagate_walk(
    history: _History,
    seeds: Mapping[str, _Coverage],
    *,
    set_aside: frozenset[str] = frozenset(),
) -> tuple[dict[str, _Coverage], dict[str, _Coverage]]:
    """Pass coverage from the seeds through provenance until it stops growing.

    Returns each checkpoint's total coverage and the part of it that reached
    the checkpoint through another one's provenance. A checkpoint in
    ``set_aside`` covers nothing and passes nothing on. Coverage only grows and
    the history is acyclic — a checkpoint's id hashes the ids it names — so
    the walk ends.
    """
    total: dict[str, _Coverage] = {}
    received: dict[str, _Coverage] = {}
    queue: deque[str] = deque()
    for checkpoint_id, coverage in seeds.items():
        if checkpoint_id in set_aside or coverage.empty:
            continue
        total[checkpoint_id] = coverage
        queue.append(checkpoint_id)
    while queue:
        checkpoint_id = queue.popleft()
        coverage = total[checkpoint_id]
        for entry in history.provenance(checkpoint_id):
            if entry.source in set_aside:
                continue
            passed = coverage.through(entry)
            if passed.empty:
                continue
            received[entry.source] = received.get(entry.source, _NOTHING).union(
                passed
            )
            grown = total.get(entry.source, _NOTHING).union(passed)
            if grown != total.get(entry.source):
                total[entry.source] = grown
                queue.append(entry.source)
    return total, received


# --- reading manifests ------------------------------------------------------


@dataclass(frozen=True)
class _Read:
    """What the walk takes from one verified manifest."""

    scope: tuple[ScopeKey, ...]
    provenance: tuple[ProvenanceEntry, ...]


#: What a read took from each manifest, by origin folder, identity and checkpoint id, for
#: the 4,096 most recently read. An entry is answered from only while its
#: manifest file is still present in that folder, and a read that failed is
#: not kept.
_READS: OrderedDict[tuple[str, str, str], _Read] = OrderedDict()
_READS_LIMIT = 4096
_READS_LOCK = threading.Lock()


def _read_manifest(origin: OriginStore, checkpoint_id: str, origin_id: str) -> _Read:
    key = (str(origin.root.absolute()), origin_id, checkpoint_id)
    with _READS_LOCK:
        cached = _READS.get(key)
        if cached is not None:
            _READS.move_to_end(key)
    if cached is not None and origin.checkpoint_path(checkpoint_id).is_file():
        return cached
    manifest = origin.read_checkpoint(checkpoint_id).manifest
    read = _Read(scope=manifest.scope, provenance=manifest.provenance)
    with _READS_LOCK:
        _READS[key] = read
        _READS.move_to_end(key)
        while len(_READS) > _READS_LIMIT:
            _READS.popitem(last=False)
    return read


class _History:
    """The manifests one question reads.

    Each read is written once: a checkpoint's read, once held, is what every
    later question of this reading reads, `selected`'s among them, and so are
    the walks and continuations kept over the reads. A manifest that is absent
    or cannot be read yet is recorded as missing rather than raised at once,
    so the walk sees everything that has arrived; the miss is held as a read
    is, `selected` asked for such a checkpoint reading the manifest and storing
    nothing, and `require_arrived` refuses by it at every later check. A
    `before_consideration` view's reading keeps the reading it was cut from
    as its parent, and its check asks the parent's with its own.
    """

    def __init__(self, origin: OriginStore, *, parent: _History | None = None) -> None:
        self._origin = origin
        self._origin_id = origin.identity().origin_id
        self._reads: dict[str, _Read | None] = {}
        self.missing: set[str] = set()
        self._parent = parent
        self._ordered: dict[str, frozenset[tuple[str, str, str, UnitRef]]] = {}
        #: Each walk `_propagate` made over these reads, by its seeds and set-aside.
        self._walks: dict[
            tuple[tuple[tuple[str, _Coverage], ...], frozenset[str]],
            tuple[Mapping[str, _Coverage], Mapping[str, _Coverage]],
        ] = {}
        self._continuations = _Continuations(self)

    def selected(self, checkpoint_id: str) -> _Read:
        """The checkpoint an operation selected; one the origin lacks is not found.

        Where these reads hold a read for the checkpoint, a view's cut read
        among them, that read is returned and nothing is read. Where they hold
        nothing for it, or a recorded miss, the manifest is read, so a
        checkpoint the origin lacks, or one that cannot be read yet, raises
        here; the read is stored only where nothing is held, a recorded miss
        staying a miss, and the read made is returned.
        """
        held = self._reads.get(checkpoint_id)
        if held is not None:
            return held
        try:
            read = _read_manifest(self._origin, checkpoint_id, self._origin_id)
        except OSError as exc:
            raise CheckpointIncompleteError(
                f"checkpoint {checkpoint_id[:12]} cannot be read yet: {exc}"
            ) from exc
        self._reads.setdefault(checkpoint_id, read)
        return read

    def provenance(self, checkpoint_id: str) -> tuple[ProvenanceEntry, ...]:
        read = self._read(checkpoint_id)
        return () if read is None else read.provenance

    def scope(self, checkpoint_id: str) -> tuple[ScopeKey, ...]:
        read = self._read(checkpoint_id)
        return () if read is None else read.scope

    def ordered_members(self, recorder: str) -> frozenset[tuple[str, str, str, UnitRef]]:
        """Members shared by ordered considerations within one publication.

        Index only groups with successive event-bearing considerations. The
        shared raw continuation reader answers source/unit continuation; this
        never rebuilds a recorder's draft or records over its whole history.
        """
        if recorder in self._ordered:
            return self._ordered[recorder]
        entries = self.provenance(recorder)
        events = [(entry, disposition, event) for entry in entries
                  for disposition in entry.units for event in disposition.events]
        answer: set[tuple[str, str, str, UnitRef]] = set()
        if len({entry.order for entry, _, _ in events}) < 2:
            self._ordered[recorder] = frozenset()
            return frozenset()
        orders: dict[tuple[str, str, str, UnitRef], set[int]] = {}
        for entry, disposition, event in events:
            key = (entry.source, event.member_family, event.source_ref, disposition.unit)
            orders.setdefault(key, set()).add(entry.order)
        for entry, disposition, event in events:
            carried = self._continuations.of(entry.source, event.member_family,
                                             event.source_ref, disposition.unit)
            for source, members in carried.items():
                for member, unit in members:
                    key = (source, event.member_family, member, unit)
                    if any(order != entry.order for order in orders.get(key, ())):
                        answer.add(key)
        self._ordered[recorder] = frozenset(answer)
        return self._ordered[recorder]

    def before_consideration(self, source: str, considered: Mapping[str, _Coverage]) -> _History:
        """Cut the selected and later local decisions, retaining adopted coverage.

        The view's reading starts from a copy of these reads, each recorder of
        ``considered`` that considers ``source`` cut at that consideration's
        order, and keeps this reading as its parent. Its cut reads are written
        once, as any read is, so every walk and continuation an answer over it
        makes reads them cut. What it misses itself is its own; its check asks
        this reading's too.
        """
        answer = _History(self._origin, parent=self)
        answer._reads = self._reads.copy()
        for recorder in considered:
            read = self._read(recorder)
            if read is None:
                continue
            selected = next((entry for entry in read.provenance if entry.source == source and entry.order), None)
            if selected is None:
                continue
            entries = []
            for entry in read.provenance:
                if entry.order == 0 or entry.order < selected.order:
                    entries.append(entry)
                elif entry.adopted_scope is not None:
                    entries.append(ProvenanceEntry(entry.source, "full", entry.adopted_scope))
            answer._reads[recorder] = replace(read, provenance=tuple(entries))
        return answer

    def _read(self, checkpoint_id: str) -> _Read | None:
        if checkpoint_id not in self._reads:
            try:
                self._reads[checkpoint_id] = _read_manifest(
                    self._origin, checkpoint_id, self._origin_id
                )
            except (NotFoundError, OSError):
                self.missing.add(checkpoint_id)
                self._reads[checkpoint_id] = None
        return self._reads[checkpoint_id]

    def require_arrived(self) -> None:
        """Wait for missing history rather than read the histories as unrelated:
        refuse where this reading, or a reading it was cut from, has recorded a
        miss."""
        missing: set[str] = set()
        reading: _History | None = self
        while reading is not None:
            missing |= reading.missing
            reading = reading._parent
        if missing:
            names = ", ".join(sorted(name[:12] for name in missing))
            raise CheckpointIncompleteError(
                f"the history this operation reads has not arrived yet: {names}"
            )


__all__ = [
    "comparison_states",
    "covered_sources",
    "held_identities",
    "held_identities_for",
    "is_covered",
    "lineage_substitutions",
    "recorded_dispositions",
    "target_unit",
]
