"""History defaults: coverage, the ordinary-repeat no-op, and comparison states.

Every checkpoint here is a real manifest written through `origin.py`'s codec into
a synthetic origin, with its unit objects written beside it, so the ancestry walk
reads what a transport would deliver. The design document's example (section
10, item 3) runs through the bookkeeping store: M integrates P and Q, keeping
both copies of A; Q2 extends Q with a new calculation C and leaves A unchanged.

A Pull offers what the incoming checkpoint changed relative to its comparison
state; `offered` reads that off the two manifests, which is the question the
comparison state exists to answer.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import random
import shutil
import time
import sys
from pathlib import Path
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    NotFoundError,
    OriginUnavailableError,
)
from openphysics.sharing import SHARING_FORMAT_VERSION, bookkeeping, operations
from openphysics.sharing.canonical import canonical_json, file_unit_id, object_hash
from openphysics.sharing.discovery import classify_checkpoint
import openphysics.sharing.history as history_module
from openphysics.sharing.history import (
    comparison_states,
    covered_sources,
    held_identities,
    is_covered,
    lineage_substitutions,
    recorded_dispositions,
)
from openphysics.sharing.origin import OriginStore, checkpoint_id_for, manifest_bytes
from openphysics.sharing.types import (
    ComparisonStates,
    FileAnchor,
    Holding,
    IdentityEvent,
    Manifest,
    OriginDraft,
    PendingSource,
    ProvenanceEntry,
    RecordedDisposition,
    UnitDisposition,
    UnitRef,
)
from openphysics.store import OpenPhysicsStore

import checkpoint_lab


GOAL_G = UnitRef(family="goal", unit_id="target-g")
GOAL_H = UnitRef(family="goal", unit_id="target-h")


#: The units each synthetic checkpoint stands for, by origin folder and
#: checkpoint id: history reads a checkpoint's scope and provenance alone, so
#: the units a test compares are kept here rather than in a database.
_UNITS: dict[tuple[str, str], dict[str, str]] = {}

#: One empty checkpoint database every synthetic checkpoint names.
_DATABASE = checkpoint_lab.a_database()


class History:
    """A synthetic origin, one checkpoint per call, through the real codec.

    Each checkpoint's manifest names one empty database, which is written beside
    it unless the checkpoint is to be still arriving; the units a checkpoint
    stands for, keyed `node-…` or `target-…`, are what `offered` compares.
    """

    def __init__(self, origin: OriginStore) -> None:
        self.origin = origin
        self.origin_id = origin.identity().origin_id
        self._clock = 0

    def manifest(
        self,
        units: Mapping[str, str],
        *,
        provenance: Sequence[ProvenanceEntry] = (),
        scope: Sequence[str] = (),
    ) -> Manifest:
        """A manifest standing for one body per unit."""
        self._clock += 1
        manifest = checkpoint_lab.a_manifest(
            checkpoint_lab.record(_DATABASE),
            origin=self.origin_id,
            created_at=f"2026-09-27T10:00:{self._clock:02d}Z",
            scope=tuple(sorted(scope)),
            provenance=tuple(provenance),
        )
        _UNITS[(str(self.origin.root), checkpoint_id_for(manifest))] = {
            unit_id: object_hash(canonical_json({"id": unit_id, "body": body}))
            for unit_id, body in units.items()
        }
        return manifest

    def checkpoint(
        self, units: Mapping[str, str], *, with_database: bool = True, **kwargs
    ) -> str:
        manifest = self.manifest(units, **kwargs)
        return checkpoint_lab.put(
            self.origin, manifest, database=_DATABASE if with_database else None
        )


def full(
    source: str, *, scope: Sequence[str] = (), units: Sequence[UnitDisposition] = ()
) -> ProvenanceEntry:
    return ProvenanceEntry(
        source=source,
        kind="full",
        scope=tuple(sorted(scope)),  # type: ignore[arg-type]
        units=tuple(units),
    )


def carried(
    source: str, units: Sequence[UnitDisposition], *, scope: Sequence[str] = ()
) -> ProvenanceEntry:
    return ProvenanceEntry(
        source=source,
        kind="units",
        scope=tuple(sorted(scope)),  # type: ignore[arg-type]
        units=tuple(units),
    )


def decided(
    unit: UnitRef, disposition: str = "retained", *events: IdentityEvent
) -> UnitDisposition:
    return UnitDisposition(unit=unit, disposition=disposition, events=events)  # type: ignore[arg-type]


def substitution(source_ref: str, local_ref: str) -> IdentityEvent:
    return IdentityEvent(
        kind="substitution",
        member_family="node",
        source_ref=source_ref,
        local_ref=local_ref,
    )


def draft(
    base: str | None = None,
    *pending: PendingSource,
    base_scope: Sequence[str] = (),
) -> OriginDraft:
    return OriginDraft(
        origin_id="origin-1111111122222222",
        base_checkpoint=base,
        base_scope=tuple(base_scope),  # type: ignore[arg-type]
        pending_sources=pending,
    )


def pending(
    source: str,
    kind: str = "full",
    *,
    scope: Sequence[str] = (),
    units: Sequence[UnitDisposition] = (),
    considered_at: str = "2026-09-27T12:00:00Z",
    consideration_seq: int = 0,
) -> PendingSource:
    return PendingSource(
        pending_source_id=f"psrc-{source[:16]}",
        source_checkpoint=source,
        kind=kind,  # type: ignore[arg-type]
        scope=tuple(scope),  # type: ignore[arg-type]
        considered_at=considered_at,
        units=tuple(units),
        consideration_seq=consideration_seq,
    )


def file_unit(family: str, path: str) -> UnitRef:
    return UnitRef(family=family, unit_id=file_unit_id(FileAnchor(kind="project"), path))


def offered(origin: OriginStore, comparison: str, incoming: str) -> set[str]:
    """The units an incoming checkpoint adds or changes relative to a comparison."""

    def objects(checkpoint_id: str) -> dict[str, str]:
        origin.read_checkpoint(checkpoint_id)
        return _UNITS[(str(origin.root), checkpoint_id)]

    before, after = objects(comparison), objects(incoming)
    return {unit_id for unit_id, digest in after.items() if before.get(unit_id) != digest}


@pytest.fixture()
def history(origin_store: OriginStore) -> History:
    return History(origin_store)


# --- the design document's example ---------------------------------------


class DesignExample:
    """O; P and Q each edit A; M integrates both, keeping Q's A as A′; Q2 adds C."""

    def __init__(self, history: History) -> None:
        self.O = history.checkpoint(
            {"target-g": "goal G", "node-a": "A as first written"}
        )
        self.P = history.checkpoint(
            {"target-g": "goal G", "node-a": "A as P has it"},
            provenance=[full(self.O)],
        )
        self.Q = history.checkpoint(
            {"target-g": "goal G", "node-a": "A as Q has it"},
            provenance=[full(self.O)],
        )
        self.kept_both = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
        self.M = history.checkpoint(
            {
                "target-g": "goal G",
                "node-a": "A as P has it",
                "node-a2": "A as Q has it",
            },
            provenance=[full(self.P), full(self.Q, units=[self.kept_both])],
        )
        self.Q2 = history.checkpoint(
            {
                "target-g": "goal G",
                "node-a": "A as Q has it",
                "node-c": "C, a new calculation",
            },
            provenance=[full(self.Q)],
        )


@pytest.fixture()
def example(history: History) -> DesignExample:
    return DesignExample(history)


@pytest.fixture()
def based_on_m(
    workspace: OpenPhysicsStore, origin_store: OriginStore, example: DesignExample
) -> OpenPhysicsStore:
    """A workspace whose draft for the origin is based on M, nothing pending."""
    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    bookkeeping.adopt_base(workspace, identity.origin_id, example.M, base_scope=())
    return workspace


def test_pulling_q2_offers_c_and_keeps_ms_treatment_of_a(
    origin_store: OriginStore, example: DesignExample, based_on_m: OpenPhysicsStore
) -> None:
    draft_m = bookkeeping.read_draft(based_on_m, origin_store.identity().origin_id)
    assert not is_covered(origin_store, draft_m, example.Q2, ())

    states = comparison_states(origin_store, draft_m, example.Q2)

    assert states == ComparisonStates(incoming=example.Q2, research=(example.Q,))
    assert not states.ambiguous
    # Relative to Q, Q2 offers C alone: A is unchanged on the incoming side, so
    # the workspace keeps M's treatment of it. Compared with M directly, A
    # would be offered again.
    assert offered(origin_store, example.Q, example.Q2) == {"node-c"}
    assert "node-a" in offered(origin_store, example.M, example.Q2)
    # M's record of Q says which local node continues Q's A.
    assert recorded_dispositions(origin_store, draft_m, example.Q) == (
        RecordedDisposition(
            source=example.Q, recorded_in=example.M, disposition=example.kept_both
        ),
    )


def test_revisiting_q_offers_qs_a_again(
    origin_store: OriginStore, example: DesignExample, based_on_m: OpenPhysicsStore
) -> None:
    origin_id = origin_store.identity().origin_id
    draft_m = bookkeeping.read_draft(based_on_m, origin_id)

    # An ordinary Pull of Q is a repeat: its comparison state is Q itself.
    assert is_covered(origin_store, draft_m, example.Q, ())
    ordinary = comparison_states(origin_store, draft_m, example.Q)
    assert ordinary.research == (example.Q,)
    assert offered(origin_store, example.Q, example.Q) == set()

    # A Revisit sets Q's consideration aside and compares against O, which the
    # history still covers through P, so Q's A is offered again.
    revisited = comparison_states(
        origin_store, draft_m, example.Q, revisit=[example.Q]
    )
    assert revisited == ComparisonStates(incoming=example.Q, research=(example.O,))
    assert offered(origin_store, example.O, example.Q) == {"node-a"}
    set_aside = recorded_dispositions(origin_store, draft_m, example.Q)
    assert [record.disposition for record in set_aside] == [example.kept_both]

    # The Revisit's own decision is recorded as a pending row, which is then
    # the most recent record of Q.
    bookkeeping.record_consideration(
        based_on_m,
        origin_id,
        source_checkpoint=example.Q,
        kind="full",
        scope=(),
        revisit=True,
        units=[decided(GOAL_G, "retained")],
    )
    after = bookkeeping.read_draft(based_on_m, origin_id)
    assert recorded_dispositions(origin_store, after, example.Q) == (
        RecordedDisposition(
            source=example.Q, recorded_in=None, disposition=decided(GOAL_G)
        ),
    )


def test_a_repeat_pull_of_a_covered_point_is_a_no_op(
    origin_store: OriginStore, example: DesignExample, based_on_m: OpenPhysicsStore
) -> None:
    origin_id = origin_store.identity().origin_id
    draft_m = bookkeeping.read_draft(based_on_m, origin_id)
    for covered in (example.M, example.P, example.Q, example.O):
        assert is_covered(origin_store, draft_m, covered, ())
    assert covered_sources(origin_store, draft_m) == tuple(
        sorted((example.M, example.P, example.Q, example.O))
    )
    # Asked under the draft's selected scope, the ask is bounded by Q's own
    # scope, which carries none of those keys.
    assert "user_notes" in draft_m.scope
    assert origin_store.read_checkpoint(example.Q).manifest.scope == ()
    assert is_covered(origin_store, draft_m, example.Q, draft_m.scope)

    # A pending Pull of Q2 covers it before any Push, and a second Pull of it
    # is then a repeat.
    bookkeeping.record_consideration(
        based_on_m,
        origin_id,
        source_checkpoint=example.Q2,
        kind="full",
        scope=(),
        revisit=False,
        units=[decided(GOAL_G)],
    )
    pulled = bookkeeping.read_draft(based_on_m, origin_id)
    assert is_covered(origin_store, pulled, example.Q2, ())
    assert example.Q2 in covered_sources(origin_store, pulled)


def test_two_incomparable_ancestors_are_reported_as_ambiguous(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A", "node-b": "B"})
    first = history.checkpoint(
        {"node-a": "A edited", "node-b": "B"}, provenance=[full(root)]
    )
    second = history.checkpoint(
        {"node-a": "A", "node-b": "B edited"}, provenance=[full(root)]
    )
    # The workspace considered both; a collaborator integrated both separately.
    elsewhere = history.checkpoint(
        {"node-a": "A edited", "node-b": "B edited", "node-d": "D"},
        provenance=[full(first), full(second)],
    )
    workspace = draft(first, pending(second))

    states = comparison_states(origin_store, workspace, elsewhere)

    assert states.research == tuple(sorted((first, second)))
    assert states.ambiguous
    assert root not in states.research


def test_a_descendant_supersedes_its_ancestor(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A"})
    middle = history.checkpoint({"node-a": "A2"}, provenance=[full(root)])
    newest = history.checkpoint({"node-a": "A3"}, provenance=[full(middle)])
    incoming = history.checkpoint(
        {"node-a": "A3", "node-c": "C"}, provenance=[full(newest), full(root)]
    )

    states = comparison_states(origin_store, draft(newest), incoming)

    assert states.research == (newest,)
    assert not states.ambiguous


# --- pending sources and unit-scoped coverage ------------------------------


def test_pending_sources_cover_their_ancestry_before_any_push(
    origin_store: OriginStore, example: DesignExample, history: History
) -> None:
    q3 = history.checkpoint(
        {"target-g": "goal G", "node-a": "A as Q has it", "node-c": "C, extended"},
        provenance=[full(example.Q2)],
    )
    workspace = draft(example.P, pending(example.Q2, units=[decided(GOAL_G)]))

    assert is_covered(origin_store, workspace, example.Q, ())
    assert comparison_states(origin_store, workspace, q3).research == (example.Q2,)


def test_revisit_sets_a_pending_consideration_aside(
    origin_store: OriginStore, example: DesignExample
) -> None:
    workspace = draft(example.P, pending(example.Q, units=[decided(GOAL_G)]))

    assert comparison_states(origin_store, workspace, example.Q2).research == (
        example.Q,
    )
    assert comparison_states(
        origin_store, workspace, example.Q2, revisit=[example.Q]
    ).research == (example.O,)


def test_a_carried_goal_compares_against_the_old_base(
    workspace: OpenPhysicsStore, origin_store: OriginStore, history: History
) -> None:
    """After Move Base from P to T carrying Goal G, a Pull of P2 compares G
    against P and everything else against the common ancestor O."""
    units = {"target-g": "goal G", "target-h": "goal H", "node-a": "A", "node-b": "B"}
    O = history.checkpoint(units)
    P = history.checkpoint({**units, "node-a": "A in P"}, provenance=[full(O)])
    T = history.checkpoint({**units, "node-b": "B in T"}, provenance=[full(O)])
    P2 = history.checkpoint({**units, "node-a": "A in P2"}, provenance=[full(P)])

    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    bookkeeping.adopt_base(workspace, identity.origin_id, P, base_scope=())
    bookkeeping.adopt_base(
        workspace,
        identity.origin_id,
        T,
        base_scope=(),
        carried=[decided(GOAL_G)],
        from_old_base=[decided(GOAL_G)],
    )
    moved = bookkeeping.read_draft(workspace, identity.origin_id)

    states = comparison_states(origin_store, moved, P2)

    assert states == ComparisonStates(
        incoming=P2, research=(O,), units={GOAL_G: (P,)}
    )
    assert not states.ambiguous
    assert not is_covered(origin_store, moved, P, ())
    assert P in covered_sources(origin_store, moved)


def test_a_units_entry_passes_on_only_the_units_it_lists(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"target-g": "G", "target-h": "H"})
    carrier = history.checkpoint(
        {"target-g": "G in carrier"},
        provenance=[carried(root, [decided(GOAL_G)])],
    )
    incoming = history.checkpoint(
        {"target-g": "G", "target-h": "H again"}, provenance=[full(root)]
    )

    states = comparison_states(origin_store, draft(carrier), incoming)

    assert states == ComparisonStates(incoming=incoming, units={GOAL_G: (root,)})
    assert not is_covered(origin_store, draft(carrier), root, ())

    # A units entry passes on only what reaches it: covered for H alone, a
    # carrier of G and H passes H on and not G.
    both = history.checkpoint(
        {"target-g": "G in both", "target-h": "H in both"},
        provenance=[carried(root, [decided(GOAL_G), decided(GOAL_H)])],
    )
    only_h = draft(None, pending(both, "units", units=[decided(GOAL_H)]))
    assert comparison_states(origin_store, only_h, incoming) == ComparisonStates(
        incoming=incoming, units={GOAL_H: (root,)}
    )


# --- scope -----------------------------------------------------------------


def test_an_excluded_category_supplies_no_comparison_value(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A"}, scope=("user_notes",))
    # Published with user notes, having considered the root without them.
    narrowed = history.checkpoint(
        {"node-a": "A"},
        provenance=[full(root, scope=())],
        scope=("user_notes",),
    )
    incoming = history.checkpoint(
        {"node-a": "A", "node-c": "C"},
        provenance=[full(root, scope=("user_notes",))],
        scope=("user_notes",),
    )
    based = draft(narrowed, base_scope=("user_notes",))

    through_narrowed = comparison_states(origin_store, based, incoming)
    assert through_narrowed == ComparisonStates(incoming=incoming, research=(root,))
    assert is_covered(origin_store, based, narrowed, ("user_notes",))
    assert not is_covered(origin_store, based, root, ("user_notes",))

    considered_whole = draft(
        narrowed, pending(root, scope=("user_notes",)), base_scope=("user_notes",)
    )
    assert comparison_states(origin_store, considered_whole, incoming) == (
        ComparisonStates(
            incoming=incoming, research=(root,), scopes={"user_notes": (root,)}
        )
    )
    assert is_covered(origin_store, considered_whole, root, ("user_notes",))


def test_a_later_point_supersedes_an_earlier_one_only_where_it_covers(
    origin_store: OriginStore, history: History
) -> None:
    earlier = history.checkpoint({"node-a": "A"}, scope=("user_notes",))
    later = history.checkpoint(
        {"node-a": "A2"}, provenance=[full(earlier, scope=())]
    )
    incoming = history.checkpoint(
        {"node-a": "A2", "node-c": "C"},
        provenance=[full(later), full(earlier, scope=("user_notes",))],
        scope=("user_notes",),
    )
    workspace = draft(later, pending(earlier, scope=("user_notes",)))

    states = comparison_states(origin_store, workspace, incoming)

    assert states == ComparisonStates(
        incoming=incoming, research=(later,), scopes={"user_notes": (earlier,)}
    )
    assert not states.ambiguous


def test_no_covered_common_history_has_no_comparison_state(
    origin_store: OriginStore, example: DesignExample
) -> None:
    states = comparison_states(origin_store, draft(), example.Q2)
    assert states == ComparisonStates(incoming=example.Q2)
    assert not states.ambiguous
    assert covered_sources(origin_store, draft()) == ()
    assert not is_covered(origin_store, draft(), example.Q2, ())


# --- recorded dispositions -------------------------------------------------


def test_a_later_record_supersedes_an_earlier_one(
    origin_store: OriginStore, history: History
) -> None:
    source = history.checkpoint({"target-g": "G"})
    rejected = decided(GOAL_G, "rejected")
    first = history.checkpoint(
        {"target-h": "H"}, provenance=[full(source, units=[rejected])]
    )
    reconsidered = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    second = history.checkpoint(
        {"target-g": "G", "target-h": "H"},
        provenance=[full(first), full(source, units=[reconsidered])],
    )

    assert recorded_dispositions(origin_store, draft(first), source) == (
        RecordedDisposition(source=source, recorded_in=first, disposition=rejected),
    )
    assert recorded_dispositions(origin_store, draft(second), source) == (
        RecordedDisposition(
            source=source, recorded_in=second, disposition=reconsidered
        ),
    )


def test_a_later_full_entry_leaves_the_units_it_does_not_list(
    origin_store: OriginStore, history: History
) -> None:
    """U carried Goal G from P, keeping both copies of A; V later pulled the
    rest of P, and G, unchanged against its comparison P, got no row. The
    substitution still maps a comparison against P."""
    units = {"target-g": "G", "target-h": "H", "node-a": "A", "node-x": "X"}
    O = history.checkpoint(units)
    P = history.checkpoint(
        {**units, "node-a": "A by P", "node-x": "X by P"}, provenance=[full(O)]
    )
    T = history.checkpoint({**units, "node-a": "A by T"}, provenance=[full(O)])
    kept = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    U = history.checkpoint(
        {**units, "node-a": "A by T", "node-a2": "A by P"},
        provenance=[full(T), carried(P, [kept])],
    )
    V = history.checkpoint(
        {**units, "node-a": "A by T", "node-a2": "A by P", "node-x": "X by P"},
        provenance=[full(U), full(P)],
    )
    P2 = history.checkpoint(
        {**units, "node-a": "A by P2", "node-x": "X by P"}, provenance=[full(P)]
    )

    assert comparison_states(origin_store, draft(V), P2).research == (P,)
    expected = (RecordedDisposition(source=P, recorded_in=U, disposition=kept),)
    assert recorded_dispositions(origin_store, draft(U), P) == expected
    assert recorded_dispositions(origin_store, draft(V), P) == expected


def test_records_from_incomparable_checkpoints_are_both_returned(
    origin_store: OriginStore, history: History
) -> None:
    source = history.checkpoint({"target-g": "G"})
    rejected = decided(GOAL_G, "rejected")
    kept = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    one = history.checkpoint({"target-h": "H1"}, provenance=[full(source, units=[rejected])])
    other = history.checkpoint(
        {"target-g": "G", "target-h": "H2"}, provenance=[full(source, units=[kept])]
    )
    merged = history.checkpoint(
        {"target-g": "G", "target-h": "H"}, provenance=[full(one), full(other)]
    )

    records = recorded_dispositions(origin_store, draft(merged), source)

    assert set(records) == {
        RecordedDisposition(source=source, recorded_in=one, disposition=rejected),
        RecordedDisposition(source=source, recorded_in=other, disposition=kept),
    }


def test_the_pending_row_supersedes_every_published_record(
    origin_store: OriginStore, history: History
) -> None:
    source = history.checkpoint({"target-g": "G", "target-h": "H"})
    published = history.checkpoint(
        {"target-g": "G"},
        provenance=[
            full(
                source,
                units=[decided(GOAL_G, "rejected"), decided(GOAL_H, "rejected")],
            )
        ],
    )
    old_base_record = pending(source, "units", units=[decided(GOAL_G)])

    records = recorded_dispositions(
        origin_store, draft(published, old_base_record), source
    )

    # The units row decided G afresh; H's published record stands.
    assert records == (
        RecordedDisposition(
            source=source, recorded_in=None, disposition=decided(GOAL_G)
        ),
        RecordedDisposition(
            source=source,
            recorded_in=published, disposition=decided(GOAL_H, "rejected")
        ),
    )


def test_a_record_counts_only_for_the_units_the_draft_covers_through_it(
    origin_store: OriginStore, history: History
) -> None:
    source = history.checkpoint({"target-g": "G", "target-h": "H"})
    recorder = history.checkpoint(
        {"target-k": "K"},
        provenance=[
            full(
                source,
                units=[decided(GOAL_G, "rejected"), decided(GOAL_H, "rejected")],
            )
        ],
    )
    workspace = draft(None, pending(recorder, "units", units=[decided(GOAL_H)]))

    assert recorded_dispositions(origin_store, workspace, source) == (
        RecordedDisposition(
            source=source,
            recorded_in=recorder, disposition=decided(GOAL_H, "rejected")
        ),
    )


# --- arrival states ----------------------------------------------------------


def test_history_that_has_not_arrived_is_waited_for(
    origin_store: OriginStore, history: History
) -> None:
    """A checkpoint is readable without its ancestry; an operation that needs
    the missing ancestor waits for it rather than read the histories as
    unrelated."""
    root = history.checkpoint({"node-a": "A"})
    unarrived = history.manifest({"node-a": "A2"}, provenance=[full(root)])
    parent = checkpoint_id_for(unarrived)
    base = history.checkpoint({"node-a": "A3"}, provenance=[full(parent)])
    incoming = history.checkpoint(
        {"node-a": "A2", "node-c": "C"}, provenance=[full(parent)]
    )
    workspace = draft(base)

    assert is_covered(origin_store, workspace, base, ())
    with pytest.raises(CheckpointIncompleteError, match=parent[:12]):
        is_covered(origin_store, workspace, root, ())
    with pytest.raises(CheckpointIncompleteError):
        covered_sources(origin_store, workspace)
    with pytest.raises(CheckpointIncompleteError):
        comparison_states(origin_store, workspace, incoming)
    with pytest.raises(CheckpointIncompleteError):
        recorded_dispositions(origin_store, workspace, root)

    origin_store.write_checkpoint(unarrived)

    assert is_covered(origin_store, workspace, root, ())
    assert comparison_states(origin_store, workspace, incoming).research == (parent,)


def test_a_checkpoint_whose_objects_are_arriving_supplies_its_provenance(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A"})
    arriving = history.checkpoint(
        {"node-a": "A2 still in transit"},
        provenance=[full(root)],
        with_database=False,
    )
    incoming = history.checkpoint(
        {"node-a": "A3", "node-c": "C"}, provenance=[full(arriving)]
    )
    assert classify_checkpoint(origin_store, arriving).state == "arriving"

    states = comparison_states(origin_store, draft(arriving), incoming)

    # The comparison is established; materializing it is what waits.
    assert states.research == (arriving,)
    assert is_covered(origin_store, draft(arriving), root, ())


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a file mode the reading user cannot bypass",
)
def test_a_manifest_that_cannot_be_read_yet_is_still_arriving(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A"})
    base = history.checkpoint({"node-a": "A2"}, provenance=[full(root)])
    path = origin_store.checkpoint_path(root)
    path.chmod(0)
    try:
        with pytest.raises(CheckpointIncompleteError):
            covered_sources(origin_store, draft(base))
        with pytest.raises(CheckpointIncompleteError):
            comparison_states(origin_store, draft(base), root)
    finally:
        path.chmod(0o644)


def test_an_invalid_manifest_in_the_history_is_invalid(
    origin_store: OriginStore, history: History
) -> None:
    root = history.checkpoint({"node-a": "A"})
    base = history.checkpoint({"node-a": "A2"}, provenance=[full(root)])
    path = origin_store.checkpoint_path(root)
    path.write_bytes(path.read_bytes()[:-2])

    with pytest.raises(CheckpointInvalidError):
        covered_sources(origin_store, draft(base))


def test_an_unsupported_manifest_in_the_history_is_unsupported(
    origin_store: OriginStore, history: History
) -> None:
    payload = json.loads(manifest_bytes(history.manifest({"node-a": "A"})))
    payload["format_version"] = SHARING_FORMAT_VERSION + 1
    raw = canonical_json(payload)
    future = checkpoint_lab.put(origin_store, raw=raw)
    base = history.checkpoint({"node-a": "A2"}, provenance=[full(future)])

    with pytest.raises(CheckpointUnsupportedError):
        covered_sources(origin_store, draft(base))


def test_an_incoming_checkpoint_the_origin_lacks_is_not_found(
    origin_store: OriginStore, example: DesignExample
) -> None:
    with pytest.raises(NotFoundError):
        comparison_states(origin_store, draft(example.M), "e" * 64)


def test_a_manifest_is_decoded_once(
    origin_store: OriginStore,
    example: DesignExample,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A checkpoint id is the hash of the bytes that verified, so a second walk
    over the same history decodes nothing again."""
    reads: list[str] = []
    real = OriginStore.read_checkpoint

    def counted(self: OriginStore, checkpoint_id: str):
        reads.append(checkpoint_id)
        return real(self, checkpoint_id)

    monkeypatch.setattr(OriginStore, "read_checkpoint", counted)
    workspace = draft(example.M)

    first = comparison_states(origin_store, workspace, example.Q2)
    assert sorted(reads) == sorted(
        (example.M, example.P, example.Q, example.O, example.Q2)
    )
    reads.clear()
    assert comparison_states(origin_store, workspace, example.Q2) == first
    assert is_covered(origin_store, workspace, example.O, ())
    assert reads == []


def test_cached_history_is_read_again_when_the_folders_origin_identity_changes(
    origin_store: OriginStore, history: History, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A prior cache hit must not bypass a new origin's checkpoint admission.
    The guard stands in for OriginStore's origin-matching validation."""
    checkpoint = history.checkpoint({"target-g": "G", "node-a": "A"})
    assert covered_sources(origin_store, draft(checkpoint)) == (checkpoint,)
    origin_file = origin_store.root / "openphysics-origin.json"
    identity = json.loads(origin_file.read_text())
    identity["origin_id"] = "origin-1111111122222222"
    origin_file.write_text(json.dumps(identity))

    def reject_foreign(self: OriginStore, checkpoint_id: str):
        raise CheckpointInvalidError("the checkpoint belongs to the previous origin")

    monkeypatch.setattr(OriginStore, "read_checkpoint", reject_foreign)
    with pytest.raises(CheckpointInvalidError, match="previous origin"):
        covered_sources(OriginStore(origin_store.root), draft(checkpoint))



# --- records along a lineage ------------------------------------------------


class KeptBothChain:
    """P1 and Q1 each edit A; M1 integrates both, keeping Q1's A as A′.

    Q extends Q1 with K and leaves A as Q1 had it; Q2 then edits A.
    """

    def __init__(self, history: History) -> None:
        self.O = history.checkpoint({"target-g": "G", "node-a": "A"})
        self.P1 = history.checkpoint(
            {"target-g": "G", "node-a": "A by P1"}, provenance=[full(self.O)]
        )
        self.Q1 = history.checkpoint(
            {"target-g": "G", "node-a": "A by Q1"}, provenance=[full(self.O)]
        )
        self.kept = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
        self.M1 = history.checkpoint(
            {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1"},
            provenance=[full(self.P1), full(self.Q1, units=[self.kept])],
        )
        self.Q = history.checkpoint(
            {"target-g": "G", "node-a": "A by Q1", "node-k": "K"},
            provenance=[full(self.Q1)],
        )
        self.Q2 = history.checkpoint(
            {"target-g": "G", "node-a": "A by Q2", "node-k": "K"},
            provenance=[full(self.Q)],
        )


def test_a_comparison_maps_through_the_events_recorded_for_its_ancestors(
    origin_store: OriginStore, history: History
) -> None:
    """The workspace pulled Q against Q1, deciding nothing new about G, so its
    record of Q lists nothing; Q2's edit to A continues M1's A′ all the same."""
    chain = KeptBothChain(history)
    M = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1", "node-k": "K"},
        provenance=[full(chain.M1), full(chain.Q)],
    )

    assert comparison_states(origin_store, draft(M), chain.Q2).research == (chain.Q,)
    assert offered(origin_store, chain.Q, chain.Q2) == {"node-a"}
    assert recorded_dispositions(origin_store, draft(M), chain.Q) == (
        RecordedDisposition(
            source=chain.Q1, recorded_in=chain.M1, disposition=chain.kept
        ),
    )


def test_a_later_event_for_a_member_replaces_an_ancestors(
    origin_store: OriginStore, history: History
) -> None:
    """Keeping both again when pulling Q mints A″, which Q's lineage now
    continues; M1's record of Q1 answers A″ for the member Q carries from Q1,
    the workspace holding it as the later decision does."""
    chain = KeptBothChain(history)
    again = decided(GOAL_G, "retained", substitution("node-a", "node-a3"))
    M = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1",
         "node-a3": "A by Q1", "node-k": "K"},
        provenance=[full(chain.M1), full(chain.Q, units=[again])],
    )

    assert set(recorded_dispositions(origin_store, draft(M), chain.Q)) == {
        RecordedDisposition(source=chain.Q, recorded_in=M, disposition=again),
        RecordedDisposition(source=chain.Q1, recorded_in=chain.M1, disposition=again),
    }

    # Two pending rows are ordered by the origin's consideration sequence.
    rows = draft(
        None,
        pending(chain.Q1, units=[chain.kept], consideration_seq=1),
        pending(chain.Q, units=[again], consideration_seq=2),
    )
    assert set(recorded_dispositions(origin_store, rows, chain.Q)) == {
        RecordedDisposition(source=chain.Q, recorded_in=None, disposition=again),
        RecordedDisposition(source=chain.Q1, recorded_in=None, disposition=again),
    }


def test_two_considerations_in_one_second_are_ordered(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    history: History,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ruling R46: pending rows are ordered by the origin's consideration
    sequence. Q1 and then Q are considered within one second of wall time, so
    their `considered_at` stamps are equal, and Q's event still replaces Q1's."""
    chain = KeptBothChain(history)
    again = decided(GOAL_G, "retained", substitution("node-a", "node-a3"))
    monkeypatch.setattr(
        "openphysics.store.sharing.utc_now", lambda: "2026-09-27T12:00:00Z"
    )
    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    for source, units in ((chain.Q1, [chain.kept]), (chain.Q, [again])):
        bookkeeping.record_consideration(
            workspace,
            identity.origin_id,
            source_checkpoint=source,
            kind="full",
            scope=(),
            revisit=False,
            units=units,
        )

    considered = bookkeeping.read_draft(workspace, identity.origin_id)
    rows = {row.source_checkpoint: row for row in considered.pending_sources}
    assert rows[chain.Q1].considered_at == rows[chain.Q].considered_at
    assert rows[chain.Q1].consideration_seq < rows[chain.Q].consideration_seq
    assert set(recorded_dispositions(origin_store, considered, chain.Q)) == {
        RecordedDisposition(source=chain.Q, recorded_in=None, disposition=again),
        RecordedDisposition(source=chain.Q1, recorded_in=None, disposition=again),
    }


def test_events_with_nothing_ordering_them_are_all_returned(
    origin_store: OriginStore, history: History
) -> None:
    chain = KeptBothChain(history)
    again = decided(GOAL_G, "retained", substitution("node-a", "node-a3"))
    # Someone who never saw M1 pulled Q and kept both.
    elsewhere = history.checkpoint(
        {"target-g": "G", "node-a": "A", "node-a3": "A by Q1", "node-k": "K"},
        provenance=[full(chain.Q, units=[again])],
    )
    merged = history.checkpoint(
        {"target-g": "G"}, provenance=[full(chain.M1), full(elsewhere)]
    )

    assert set(recorded_dispositions(origin_store, draft(merged), chain.Q)) == {
        RecordedDisposition(source=chain.Q, recorded_in=elsewhere, disposition=again),
        RecordedDisposition(
            source=chain.Q1, recorded_in=chain.M1, disposition=chain.kept
        ),
    }


def test_revisit_sets_aside_the_decisions_of_the_revisited_consideration(
    origin_store: OriginStore, history: History
) -> None:
    """Q's own record of Q1 entered the history only through considering Q, and
    M's records name Q: revisiting Q sets their decisions aside — M's rejection
    of H — and keeps their identity events (ruling R38)."""
    O = history.checkpoint({"target-g": "G", "node-a": "A", "node-b": "B"})
    Q1 = history.checkpoint(
        {"target-g": "G", "node-a": "A", "node-b": "B by Q1"}, provenance=[full(O)]
    )
    q_kept = decided(GOAL_G, "retained", substitution("node-b", "node-b2"))
    Q = history.checkpoint(
        {"target-g": "G", "target-h": "H", "node-a": "A by Q", "node-b": "B",
         "node-b2": "B by Q1"},
        provenance=[full(Q1, units=[q_kept])],
    )
    m_kept = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    m_rejected = decided(GOAL_H, "rejected")
    M = history.checkpoint(
        {"target-g": "G", "node-a": "A", "node-a2": "A by Q"},
        provenance=[full(Q, units=[m_kept, m_rejected])],
    )

    assert set(recorded_dispositions(origin_store, draft(M), Q)) == {
        RecordedDisposition(source=Q, recorded_in=M, disposition=m_kept),
        RecordedDisposition(source=Q, recorded_in=M, disposition=m_rejected),
        RecordedDisposition(source=Q1, recorded_in=Q, disposition=q_kept),
    }
    assert set(recorded_dispositions(origin_store, draft(M), Q, revisit=[Q])) == {
        RecordedDisposition(source=Q, recorded_in=M, disposition=m_kept),
        RecordedDisposition(source=Q1, recorded_in=Q, disposition=q_kept),
    }


def test_a_revisit_keeps_the_decisions_it_does_not_set_aside(
    origin_store: OriginStore, history: History
) -> None:
    """A record of another checkpoint keeps its decisions whole under a Revisit
    of Q, removals among them."""
    trace = Section11(history)
    removed = decided(
        GOAL_G, "retained",
        IdentityEvent(kind="removal", member_family="node", source_ref="node-a",
                      decision="kept_flagged"),
    )
    ada = draft(trace.P, pending(trace.R, units=[removed]), pending(trace.Q))

    assert recorded_dispositions(origin_store, ada, trace.S, revisit=[trace.Q]) == (
        RecordedDisposition(source=trace.R, recorded_in=None, disposition=removed),
    )


def test_a_later_record_replaces_only_the_units_it_decided(
    origin_store: OriginStore, history: History
) -> None:
    source = history.checkpoint({"target-g": "G", "target-h": "H"})
    earlier = history.checkpoint(
        {"target-k": "K"}, provenance=[full(source, units=[decided(GOAL_G, "rejected")])]
    )
    later = history.checkpoint(
        {"target-k": "K2"},
        provenance=[full(earlier), carried(source, [decided(GOAL_H, "rejected")])],
    )

    assert recorded_dispositions(origin_store, draft(later), source) == (
        RecordedDisposition(
            source=source, recorded_in=earlier, disposition=decided(GOAL_G, "rejected")
        ),
        RecordedDisposition(
            source=source, recorded_in=later, disposition=decided(GOAL_H, "rejected")
        ),
    )


def test_a_push_under_a_narrower_scope_keeps_the_published_records(
    workspace: OpenPhysicsStore, origin_store: OriginStore, history: History
) -> None:
    """A source considered under two scope keys, then pushed under one: the
    base's entry carries the published key's decisions and the research
    state's, and the kept pending row the other key's."""
    note = file_unit("user_note_file", "user-notes/n.md")
    plan = file_unit("main_agent_file", ".openphysics/main_agent/plan.md")
    carries = ("main_agent", "presentation", "user_notes")
    units = {"target-g": "G", "target-h": "H", "node-a": "A"}
    S = history.checkpoint(units, scope=carries)
    kept_both = decided(GOAL_H, "retained", substitution("node-a", "node-a2"))
    renamed = decided(
        note,
        "retained",
        IdentityEvent(
            kind="substitution",
            member_family="user_note_file",
            source_ref="user-notes/n.md",
            local_ref="user-notes/n_1a2b3c4d.md",
        ),
    )
    decisions = [decided(GOAL_G, "rejected"), kept_both, renamed, decided(plan, "rejected")]

    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    bookkeeping.record_consideration(
        workspace,
        identity.origin_id,
        source_checkpoint=S,
        kind="full",
        scope=("main_agent", "user_notes"),
        revisit=False,
        units=decisions,
    )
    provenance = bookkeeping.provenance_for_push(
        workspace, identity.origin_id, scope=("user_notes",)
    )
    B = history.checkpoint(
        {"target-h": "H", "node-a": "A", "node-a2": "A by S"},
        provenance=provenance,
        scope=("user_notes",),
    )
    bookkeeping.consume_publication(
        workspace, identity.origin_id, B, provenance=provenance, scope=("user_notes",)
    )
    pushed = bookkeeping.read_draft(workspace, identity.origin_id)
    assert pushed.base_checkpoint == B
    assert [(row.scope, row.units) for row in pushed.pending_sources] == [
        (("main_agent",), (decided(plan, "rejected"),))
    ]

    for key in ("main_agent", "user_notes"):
        assert is_covered(origin_store, pushed, S, (key,))
    assert not is_covered(origin_store, pushed, S, ("presentation",))

    incoming = history.checkpoint(
        {**units, "node-c": "C"}, provenance=[full(S, scope=carries)], scope=carries
    )
    states = comparison_states(origin_store, pushed, incoming)
    assert states == ComparisonStates(
        incoming=incoming,
        research=(S,),
        scopes={"main_agent": (S,), "user_notes": (S,)},
    )
    assert not states.ambiguous

    assert set(recorded_dispositions(origin_store, pushed, S)) == {
        RecordedDisposition(source=S, recorded_in=B, disposition=decided(GOAL_G, "rejected")),
        RecordedDisposition(source=S, recorded_in=B, disposition=kept_both),
        RecordedDisposition(source=S, recorded_in=B, disposition=renamed),
        RecordedDisposition(source=S, recorded_in=None, disposition=decided(plan, "rejected")),
    }


# --- the scope an ordinary repeat is asked under ----------------------------


def test_a_repeat_pull_under_the_selected_scope_is_a_no_op(
    workspace: OpenPhysicsStore, origin_store: OriginStore, history: History
) -> None:
    """The ask is bounded by the checkpoint's own scope; a key the checkpoint
    carries and the history never considered still counts."""
    narrow = history.checkpoint({"node-a": "A"})
    carrying = history.checkpoint({"node-a": "A"}, scope=("user_notes",))
    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    bookkeeping.adopt_base(workspace, identity.origin_id, narrow, base_scope=())
    based = bookkeeping.read_draft(workspace, identity.origin_id)
    assert "user_notes" in based.scope

    assert is_covered(origin_store, based, narrow, based.scope)
    carried_without_notes = draft(
        None, pending(carrying, scope=()), base_scope=()
    )
    assert is_covered(origin_store, carried_without_notes, carrying, ())
    assert not is_covered(
        origin_store, carried_without_notes, carrying, based.scope
    )


# --- Revisit's reach (R14) ---------------------------------------------------


def test_revisiting_a_checkpoint_its_ancestors_came_through_has_no_comparison(
    origin_store: OriginStore, history: History
) -> None:
    """O was only ever considered through Q, so revisiting Q leaves no covered
    comparison state and Q's snapshot is offered under the union rules."""
    O = history.checkpoint({"target-g": "G", "node-a": "A", "node-k": "K"})
    Q = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q", "node-k": "K"}, provenance=[full(O)]
    )
    M = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q", "node-k": "K by M"},
        provenance=[full(Q)],
    )

    assert comparison_states(origin_store, draft(M), Q, revisit=[Q]) == (
        ComparisonStates(incoming=Q)
    )


def test_revisit_re_offers_a_goal_rejected_at_a_first_pull(
    origin_store: OriginStore, history: History
) -> None:
    """A first Pull with no base took all of Q and rejected Goal R, which Q
    carries unchanged from O. Revisiting Q offers R again; compared against O,
    R would be unchanged and not offered."""
    goal_r = UnitRef(family="goal", unit_id="target-r")
    O = history.checkpoint({"target-g": "G", "target-r": "R", "node-a": "A"})
    Q = history.checkpoint(
        {"target-g": "G", "target-r": "R", "node-a": "A by Q"}, provenance=[full(O)]
    )
    rejected = decided(goal_r, "rejected")
    M = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q", "node-w": "local work"},
        provenance=[full(Q, units=[rejected])],
    )

    assert comparison_states(origin_store, draft(M), Q, revisit=[Q]).research == ()
    assert "target-r" not in offered(origin_store, O, Q)
    assert recorded_dispositions(origin_store, draft(M), Q) == (
        RecordedDisposition(source=Q, recorded_in=M, disposition=rejected),
    )
    assert recorded_dispositions(origin_store, draft(M), Q, revisit=[Q]) == ()


# --- coverage through a full entry's scope -----------------------------------


def test_a_full_entry_does_not_pass_on_a_unit_outside_its_scope(
    origin_store: OriginStore, history: History
) -> None:
    """The draft covers X's user note alone; X considered S without user notes,
    so none of S is covered."""
    note = file_unit("user_note_file", "user-notes/n.md")
    S = history.checkpoint({"node-a": "A"}, scope=("user_notes",))
    X = history.checkpoint(
        {"node-a": "A2"}, provenance=[full(S, scope=())], scope=("user_notes",)
    )
    incoming = history.checkpoint(
        {"node-a": "A3"},
        provenance=[full(S, scope=("user_notes",))],
        scope=("user_notes",),
    )
    workspace = draft(
        None, pending(X, "units", scope=("user_notes",), units=[decided(note)])
    )

    assert covered_sources(origin_store, workspace) == (X,)
    assert comparison_states(origin_store, workspace, incoming) == ComparisonStates(
        incoming=incoming
    )


# --- the read cache ------------------------------------------------------------


def test_a_kept_read_answers_only_where_the_manifest_is_present(
    tmp_path: Path, origin_store: OriginStore, history: History
) -> None:
    X = history.checkpoint({"node-a": "A"})
    Y = history.checkpoint({"node-a": "A2"}, provenance=[full(X)])
    assert covered_sources(origin_store, draft(Y)) == tuple(sorted((X, Y)))

    # Another origin that lacks the checkpoint.
    other = OriginStore.create(tmp_path / "other", label="Other", audience="personal")
    with pytest.raises(NotFoundError):
        comparison_states(other, draft(), X)

    # A copy of this origin whose manifest bytes are damaged is read in its own
    # right, not answered from what the first folder verified.
    copy = tmp_path / "copy"
    shutil.copytree(origin_store.root, copy)
    damaged = OriginStore(copy).checkpoint_path(X)
    damaged.write_bytes(damaged.read_bytes()[:-2])
    with pytest.raises(CheckpointInvalidError):
        covered_sources(OriginStore(copy), draft(Y))

    # The folder gone: unavailable, as an unkept read would be.
    shutil.rmtree(origin_store.root)
    with pytest.raises(OriginUnavailableError):
        covered_sources(origin_store, draft(Y))


def test_an_ancestors_record_counts_only_for_what_the_source_carries_from_it(
    origin_store: OriginStore, history: History
) -> None:
    """Q carries Goal H from Q1 and not G, so M1's decision about G does not
    map a comparison against Q. Q's own entry is a record of Q1's H too, and
    nothing orders it against M1's."""
    Q1 = history.checkpoint({"target-g": "G", "target-h": "H"})
    about_g = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    about_h = decided(GOAL_H, "retained", substitution("node-b", "node-b2"))
    M1 = history.checkpoint(
        {"target-g": "G", "target-h": "H"},
        provenance=[full(Q1, units=[about_g, about_h])],
    )
    Q = history.checkpoint(
        {"target-g": "Q's own G", "target-h": "H"},
        provenance=[carried(Q1, [decided(GOAL_H)])],
    )
    M = history.checkpoint(
        {"target-g": "G", "target-h": "H"}, provenance=[full(M1), full(Q)]
    )

    assert set(recorded_dispositions(origin_store, draft(M), Q)) == {
        RecordedDisposition(source=Q1, recorded_in=M1, disposition=about_h),
        RecordedDisposition(source=Q1, recorded_in=Q, disposition=decided(GOAL_H)),
    }
    rows = draft(None, pending(Q1, units=[about_g, about_h]), pending(Q))
    assert recorded_dispositions(origin_store, rows, Q) == (
        RecordedDisposition(source=Q1, recorded_in=None, disposition=about_h),
    )



def test_keep_boths_on_incomparable_ancestors_are_both_returned(
    origin_store: OriginStore, history: History
) -> None:
    """Q1 and R1 are incomparable ancestors of Q, each kept both by the
    workspace. Nothing says which copy Q's A continues, so both events are
    returned for the reader to expose."""
    O = history.checkpoint({"target-g": "G", "node-a": "A"})
    P1 = history.checkpoint({"target-g": "G", "node-a": "A by P1"}, provenance=[full(O)])
    Q1 = history.checkpoint({"target-g": "G", "node-a": "A by Q1"}, provenance=[full(O)])
    R1 = history.checkpoint({"target-g": "G", "node-a": "A by R1"}, provenance=[full(O)])
    from_q1 = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    from_r1 = decided(GOAL_G, "retained", substitution("node-a", "node-a3"))
    M1 = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1"},
        provenance=[full(P1), full(Q1, units=[from_q1])],
    )
    M2 = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1",
         "node-a3": "A by R1"},
        provenance=[full(M1), full(R1, units=[from_r1])],
    )
    Q = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q1"}, provenance=[full(Q1), full(R1)]
    )
    M3 = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a2": "A by Q1",
         "node-a3": "A by R1"},
        provenance=[full(M2), full(Q)],
    )
    Q2 = history.checkpoint({"target-g": "G", "node-a": "A by Q2"}, provenance=[full(Q)])

    assert comparison_states(origin_store, draft(M3), Q2).research == (Q,)
    assert set(recorded_dispositions(origin_store, draft(M3), Q)) == {
        RecordedDisposition(source=Q1, recorded_in=M1, disposition=from_q1),
        RecordedDisposition(source=R1, recorded_in=M2, disposition=from_r1),
    }


def test_revisiting_an_ancestor_does_not_replace_its_descendants_event(
    origin_store: OriginStore, history: History
) -> None:
    """Ma kept Q's A as A‴; the later Mb revisited Q's ancestor Q1 and kept its
    older A as A″. Q2's A continues Q's, so Mb's event about Q1 does not
    replace Ma's about Q: both are returned."""
    O = history.checkpoint({"target-g": "G", "node-a": "A"})
    P1 = history.checkpoint({"target-g": "G", "node-a": "A by P1"}, provenance=[full(O)])
    Q1 = history.checkpoint({"target-g": "G", "node-a": "A by Q1"}, provenance=[full(O)])
    Q = history.checkpoint({"target-g": "G", "node-a": "A by Q"}, provenance=[full(Q1)])
    from_q = decided(GOAL_G, "retained", substitution("node-a", "node-a3"))
    from_q1 = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    Ma = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a3": "A by Q"},
        provenance=[full(P1), full(Q, units=[from_q])],
    )
    Mb = history.checkpoint(
        {"target-g": "G", "node-a": "A by P1", "node-a3": "A by Q",
         "node-a2": "A by Q1"},
        provenance=[full(Ma), full(Q1, units=[from_q1])],
    )
    Q2 = history.checkpoint({"target-g": "G", "node-a": "A by Q2"}, provenance=[full(Q)])

    assert comparison_states(origin_store, draft(Mb), Q2).research == (Q,)
    assert set(recorded_dispositions(origin_store, draft(Mb), Q)) == {
        RecordedDisposition(source=Q, recorded_in=Ma, disposition=from_q),
        RecordedDisposition(source=Q1, recorded_in=Mb, disposition=from_q1),
    }


def test_a_second_push_keeps_the_first_pushs_records(
    workspace: OpenPhysicsStore, origin_store: OriginStore, history: History
) -> None:
    """A source considered under two keys is pushed under one, then the next
    Push publishes the remainder: the first Push's records of the research
    state stand beside the remainder's."""
    plan = file_unit("main_agent_file", ".openphysics/main_agent/plan.md")
    S = history.checkpoint(
        {"target-g": "G", "target-h": "H"}, scope=("main_agent", "user_notes")
    )
    kept_both = decided(GOAL_H, "retained", substitution("node-a", "node-a2"))
    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    bookkeeping.record_consideration(
        workspace,
        identity.origin_id,
        source_checkpoint=S,
        kind="full",
        scope=("main_agent", "user_notes"),
        revisit=False,
        units=[decided(GOAL_G, "rejected"), kept_both, decided(plan, "rejected")],
    )
    bases = []
    for scope in (("user_notes",), ("main_agent", "user_notes")):
        provenance = bookkeeping.provenance_for_push(
            workspace, identity.origin_id, scope=scope
        )
        base = history.checkpoint(
            {"target-h": "H"}, provenance=provenance, scope=scope
        )
        bookkeeping.consume_publication(
            workspace, identity.origin_id, base, provenance=provenance, scope=scope
        )
        bases.append(base)
    first = bases[0]
    pushed = bookkeeping.read_draft(workspace, identity.origin_id)
    records = set(recorded_dispositions(origin_store, pushed, S))

    assert {
        RecordedDisposition(
            source=S, recorded_in=first, disposition=decided(GOAL_G, "rejected")
        ),
        RecordedDisposition(source=S, recorded_in=first, disposition=kept_both),
    } <= records
    assert {
        record.disposition for record in records if record.disposition.unit == plan
    } == {decided(plan, "rejected")}


def test_records_of_a_checkpoint_the_origin_lacks_are_not_found(
    origin_store: OriginStore, example: DesignExample
) -> None:
    with pytest.raises(NotFoundError):
        recorded_dispositions(origin_store, draft(example.M), "e" * 64)


# --- the incoming lineage's substitutions (ruling R36) ---------------------


class Section11:
    """The design's section 11 keep-both, seen from the collaborator whose copy
    received the fresh uid.

    Ada publishes P, then Q with her reading of A; Bob, from P, publishes R with
    his. Bob pulls Q and keeps both, his copy of Ada's A under A′, and publishes
    S with parents R and Q.
    """

    def __init__(self, history: History) -> None:
        self.P = history.checkpoint({"target-g": "G", "node-a": "A"})
        self.Q = history.checkpoint(
            {"target-g": "G", "node-a": "A1"}, provenance=[full(self.P)]
        )
        self.R = history.checkpoint(
            {"target-g": "G", "node-a": "A2"}, provenance=[full(self.P)]
        )
        self.kept = decided(GOAL_G, "retained", substitution("node-a", "node-a1"))
        self.S = history.checkpoint(
            {"target-g": "G", "node-a": "A2", "node-a1": "A1"},
            provenance=[full(self.R), full(self.Q, units=[self.kept])],
        )


def test_the_incoming_lineage_says_which_of_its_units_continues_a_covered_member(
    origin_store: OriginStore, history: History
) -> None:
    """S records that its A′ continues Q's A; Ada covers Q, whether or not she
    has pulled R, and a draft covering nothing S carries is answered nothing."""
    trace = Section11(history)
    continues = {trace.Q: (substitution("node-a", "node-a1"),)}

    assert lineage_substitutions(origin_store, draft(trace.Q), trace.S) == continues
    after_r = draft(trace.Q, pending(trace.R))
    assert lineage_substitutions(origin_store, after_r, trace.S) == continues
    unrelated = history.checkpoint({"target-h": "H"})
    assert lineage_substitutions(origin_store, draft(unrelated), trace.S) == {}


def test_the_identity_a_member_is_held_under_composes_along_the_lineage(
    origin_store: OriginStore, history: History
) -> None:
    """Carol carries S unrenamed into T; Dan keeps both of T's A′ in U, his copy
    under A″: U holds Q's A as A″, and S's A′ too where the draft covers S."""
    trace = Section11(history)
    T = history.checkpoint(
        {"target-g": "G", "node-a": "A2", "node-a1": "A1", "node-k": "K"},
        provenance=[full(trace.S)],
    )
    assert lineage_substitutions(origin_store, draft(trace.Q), T) == {
        trace.Q: (substitution("node-a", "node-a1"),)
    }
    again = decided(GOAL_G, "retained", substitution("node-a1", "node-a9"))
    U = history.checkpoint(
        {"target-g": "G", "node-a": "A2", "node-a1": "A1 by Dan", "node-a9": "A1"},
        provenance=[full(T, units=[again])],
    )

    assert lineage_substitutions(origin_store, draft(trace.Q), U) == {
        trace.Q: (substitution("node-a", "node-a9"),)
    }
    assert lineage_substitutions(
        origin_store, draft(trace.Q, pending(trace.S)), U
    ) == {trace.Q: (substitution("node-a", "node-a9"),)}
    # T itself is covered here, so Dan's own record of T is answered as well.
    assert lineage_substitutions(origin_store, draft(T), U) == {
        T: (substitution("node-a1", "node-a9"),),
        trace.Q: (substitution("node-a", "node-a9"),),
    }


def test_a_member_two_paths_carry_differently_has_both_identities(
    origin_store: OriginStore, history: History
) -> None:
    """V merges S, which renamed Q's A, and Q itself, which did not."""
    trace = Section11(history)
    V = history.checkpoint(
        {"target-g": "G", "node-a": "A1", "node-a1": "A1"},
        provenance=[full(trace.S), full(trace.Q)],
    )

    assert lineage_substitutions(origin_store, draft(trace.Q), V) == {
        trace.Q: (substitution("node-a", "node-a"), substitution("node-a", "node-a1"))
    }


def test_a_member_the_draft_renamed_is_answered_with_the_identity_the_checkpoint_holds(
    origin_store: OriginStore, history: History
) -> None:
    """Ada kept both of Q's A as A2 herself. Erin carried Q unrenamed into E,
    and Fay kept both of E's A in F, which the draft does not cover: F holds
    Q's A as A7, and only Ada's own record of Q names that member."""
    trace = Section11(history)
    mine = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    E = history.checkpoint(
        {"target-g": "G", "node-a": "A1", "node-e": "E"}, provenance=[full(trace.Q)]
    )
    theirs = decided(GOAL_G, "retained", substitution("node-a", "node-a7"))
    F = history.checkpoint(
        {"target-g": "G", "node-a": "A by Fay", "node-a7": "A1"},
        provenance=[full(E, units=[theirs])],
    )
    ada = draft(trace.P, pending(trace.Q, units=[mine]))

    assert lineage_substitutions(origin_store, ada, F) == {
        trace.Q: (substitution("node-a", "node-a7"),)
    }
    # Without Ada's record nothing names Q's A: F's rename is of E's, which
    # the draft does not cover.
    assert lineage_substitutions(origin_store, draft(trace.P, pending(trace.Q)), F) == {}


def test_only_members_a_substitution_names_are_answered(
    origin_store: OriginStore, history: History
) -> None:
    """Fay adds N in F from Q; Gil keeps both of F's N in W. The draft covers Q,
    which never held N, so W's rename of N says nothing about Q."""
    trace = Section11(history)
    F = history.checkpoint(
        {"target-g": "G", "node-a": "A1", "node-n": "N"}, provenance=[full(trace.Q)]
    )
    kept_n = decided(GOAL_G, "retained", substitution("node-n", "node-n2"))
    W = history.checkpoint(
        {"target-g": "G", "node-a": "A1", "node-n": "N by Gil", "node-n2": "N"},
        provenance=[full(F, units=[kept_n])],
    )

    assert lineage_substitutions(origin_store, draft(trace.Q), W) == {}
    assert lineage_substitutions(origin_store, draft(F), W) == {
        F: (substitution("node-n", "node-n2"),)
    }


def test_a_member_is_answered_only_where_the_draft_covers_its_unit(
    origin_store: OriginStore, history: History
) -> None:
    trace = Section11(history)
    only_h = draft(None, pending(trace.Q, "units", units=[decided(GOAL_H)]))

    assert lineage_substitutions(origin_store, only_h, trace.S) == {}


def test_the_lineage_answer_keeps_what_a_revisit_would_set_aside(
    origin_store: OriginStore, history: History
) -> None:
    """Identity events stay through a Revisit (ruling R38): S's record of Q is
    answered whichever checkpoint an operation revisits, since the answer takes
    no Revisit."""
    trace = Section11(history)
    ada = draft(trace.P, pending(trace.Q))

    assert lineage_substitutions(origin_store, ada, trace.S) == {
        trace.Q: (substitution("node-a", "node-a1"),)
    }


# --- the draft's records in the workspace's identities ----------------------


class ThreeCollaborators:
    """Ada's P1 and Bob's B1 each read A from P0. Ada pulls B1 keeping both, so
    P2 holds Bob's A as A′; Bob pulls P2, his alignment holding P2's A′ at his
    A and displacing P2's A to A″, and publishes B2; Carl builds X on P2,
    revising A′."""

    def __init__(self, history: History) -> None:
        self.P0 = history.checkpoint({"target-g": "G", "node-a": "a0"})
        self.P1 = history.checkpoint(
            {"target-g": "G", "node-a": "a1"}, provenance=[full(self.P0)]
        )
        self.B1 = history.checkpoint(
            {"target-g": "G", "node-a": "b1"}, provenance=[full(self.P0)]
        )
        self.kept = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
        self.P2 = history.checkpoint(
            {"target-g": "G", "node-a": "a1", "node-a2": "b1"},
            provenance=[full(self.P1), full(self.B1, units=[self.kept])],
        )
        self.B2 = history.checkpoint(
            {"target-g": "G", "node-a": "b1", "node-a3": "a1"},
            provenance=[
                full(self.B1),
                full(
                    self.P2,
                    units=[
                        decided(
                            GOAL_G,
                            "retained",
                            substitution("node-a2", "node-a"),
                            substitution("node-a", "node-a3"),
                        )
                    ],
                ),
            ],
        )
        self.X = history.checkpoint(
            {"target-g": "G", "node-a": "a1", "node-a2": "b1 revised by Carl"},
            provenance=[full(self.P2)],
        )


def test_a_collaborators_entry_about_the_base_decides_nothing_of_it(
    origin_store: OriginStore, history: History
) -> None:
    """Ada's base is P2; her no-op Pull of B2 recorded B2's units at her own
    identities. B2's entry about P2 is in Bob's identities and P2 is held as
    Ada adopted it, so X's A′ is compared with Ada's A′: the answer is the one
    she gets without B2 pending (fleet review library-005)."""
    trace = ThreeCollaborators(history)
    ada_row = decided(
        GOAL_G,
        "retained",
        substitution("node-a", "node-a2"),
        substitution("node-a3", "node-a"),
    )
    expected = (
        RecordedDisposition(source=trace.B1, recorded_in=trace.P2, disposition=trace.kept),
    )

    assert recorded_dispositions(origin_store, draft(trace.P2), trace.X) == expected
    ada = draft(trace.P2, pending(trace.B2, units=[ada_row]))
    assert recorded_dispositions(origin_store, ada, trace.X) == expected
    assert recorded_dispositions(origin_store, ada, trace.P2) == expected
    assert lineage_substitutions(origin_store, ada, trace.X) == {
        trace.B1: (substitution("node-a", "node-a2"),)
    }


def test_an_entry_of_a_pulled_checkpoint_answers_in_the_workspaces_identities(
    origin_store: OriginStore, history: History
) -> None:
    """Bob kept Carl's A as A′ in B; Ada's Pull of B held B's A′ at her A⁗. B's
    entry about C is in Bob's identities, and it answers as Ada holds B's A′."""
    O = history.checkpoint({"target-g": "G", "node-a": "A"})
    C = history.checkpoint({"target-g": "G", "node-a": "A by C"}, provenance=[full(O)])
    bobs = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    B = history.checkpoint(
        {"target-g": "G", "node-a": "A by B", "node-a2": "A by C"},
        provenance=[full(O), full(C, units=[bobs])],
    )
    X = history.checkpoint(
        {"target-g": "G", "node-a": "A by C, revised"}, provenance=[full(C)]
    )
    adas = decided(GOAL_G, "retained", substitution("node-a2", "node-a5"))
    ada = draft(O, pending(B, units=[adas]))

    assert recorded_dispositions(origin_store, ada, X) == (
        RecordedDisposition(
            source=C,
            recorded_in=B,
            disposition=decided(GOAL_G, "retained", substitution("node-a", "node-a5")),
        ),
    )


def test_a_later_event_replaces_only_the_member_its_checkpoint_carries(
    origin_store: OriginStore, history: History
) -> None:
    """P2 holds B1's A as A′, and its own A is Ada's reading. Keeping both of
    P2's A when pulling it says nothing about B1's A, whose record stands."""
    trace = ThreeCollaborators(history)
    again = decided(GOAL_G, "retained", substitution("node-a", "node-a7"))
    workspace = draft(trace.P1, pending(trace.P2, units=[again]))

    assert set(recorded_dispositions(origin_store, workspace, trace.X)) == {
        RecordedDisposition(source=trace.P2, recorded_in=None, disposition=again),
        RecordedDisposition(source=trace.B1, recorded_in=trace.P2, disposition=trace.kept),
    }


def test_a_later_decision_about_a_renamed_member_is_the_one_the_workspace_holds(
    origin_store: OriginStore, history: History
) -> None:
    """The workspace kept Q1's A as A′, then pulled Q, which holds Q1's A as
    A⁗, and kept Q's A⁗ as A⁶: Q1's A is held as the later decision holds it,
    so Q2, carrying it as A⁗, reaches one local identity."""
    O = history.checkpoint({"target-g": "G", "node-a": "A"})
    Q1 = history.checkpoint({"target-g": "G", "node-a": "A by Q1"}, provenance=[full(O)])
    Q = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q", "node-a4": "A by Q1"},
        provenance=[full(O), full(Q1, units=[decided(GOAL_G, "retained", substitution("node-a", "node-a4"))])],
    )
    Q2 = history.checkpoint(
        {"target-g": "G", "node-a": "A by Q", "node-a4": "A by Q2"}, provenance=[full(Q)]
    )
    first = decided(GOAL_G, "retained", substitution("node-a", "node-a2"))
    second = decided(GOAL_G, "retained", substitution("node-a4", "node-a6"))
    workspace = draft(
        None,
        pending(Q1, units=[first], consideration_seq=1),
        pending(Q, units=[second], consideration_seq=2),
    )

    assert set(recorded_dispositions(origin_store, workspace, Q2)) == {
        RecordedDisposition(source=Q, recorded_in=None, disposition=second),
        RecordedDisposition(
            source=Q1,
            recorded_in=None,
            disposition=decided(GOAL_G, "retained", substitution("node-a", "node-a6")),
        ),
    }


@pytest.mark.parametrize("published", [False, True], ids=["pending", "published"])
def test_a_base_member_follows_a_later_keep_both_of_the_aligned_copy(
    origin_store: OriginStore, history: History, published: bool
) -> None:
    """Compose the incoming renamed path, preserving its source's other copy."""
    S = history.checkpoint({"target-g": "G", "node-a": "Dan"})
    X = history.checkpoint(
        {"target-g": "G", "node-a": "Ada", "node-a2": "Dan revised by Ada"},
        provenance=[full(S, units=[decided(GOAL_G, "retained", substitution("node-a", "node-a2"))])],
    )
    X2 = history.checkpoint(
        {"target-g": "G", "node-a": "Ada", "node-a2": "Ada's next revision"},
        provenance=[full(X)],
    )
    decision = decided(
        GOAL_G, "retained", substitution("node-a", "node-a3"),
        substitution("node-a2", "node-a4"),
    )
    workspace = draft(S, pending(X, units=[decision], consideration_seq=1))
    if published:
        Z = history.checkpoint(
            {"target-g": "G", "node-a": "Dan's second", "node-a3": "Ada", "node-a4": "Ada's revision"},
            provenance=[full(S), full(X, units=[decision])],
        )
        workspace = draft(Z)

    held = held_identities(origin_store, workspace, X2)
    assert held.held(S, "node", "node-a", GOAL_G) == Holding(
        side=frozenset({"node-a2"}),
        workspace=frozenset({"node-a4"}),
        routes=frozenset({("node-a2", "node-a4")}) if not published else None,
    )
    assert held.held(X, "node", "node-a2", GOAL_G) == Holding(
        side=frozenset({"node-a2"}), workspace=frozenset({"node-a4"})
    )
    assert held.held(X, "node", "node-a", GOAL_G) == Holding(
        side=frozenset({"node-a"}), workspace=frozenset({"node-a3"})
    )
    before = held.before_consideration(X)
    assert before.held(S, "node", "node-a", GOAL_G) == Holding(
        side=frozenset({"node-a2"}), workspace=frozenset({"node-a"})
    )


def test_a_base_holding_follows_the_latest_pending_identity_event(
    origin_store: OriginStore, history: History
) -> None:
    """The incoming renamed path follows later continuing pending decisions."""
    S = history.checkpoint({"target-g": "G", "node-a": "Dan"})
    X = history.checkpoint(
        {"target-g": "G", "node-a2": "Dan revised by Ada"},
        provenance=[full(S, units=[decided(GOAL_G, "retained", substitution("node-a", "node-a2"))])],
    )
    X2 = history.checkpoint(
        {"target-g": "G", "node-a2": "Ada's next revision"}, provenance=[full(X)],
    )
    workspace = draft(
        S,
        pending(X2, units=[decided(GOAL_G, "retained", substitution("node-a2", "node-a5"))], consideration_seq=2),
        pending(X, units=[decided(GOAL_G, "retained", substitution("node-a2", "node-a4"))], consideration_seq=1),
    )
    held = held_identities(origin_store, workspace, X2)
    assert held.held(S, "node", "node-a", GOAL_G) == Holding(
        side=frozenset({"node-a2"}), workspace=frozenset({"node-a5"}),
        routes=frozenset({("node-a2", "node-a5")}),
    )
    assert held.held(X, "node", "node-a2", GOAL_G) == Holding(
        side=frozenset({"node-a2"}), workspace=frozenset({"node-a5"})
    )
    before = held.before_consideration(X)
    assert before.held(S, "node", "node-a", GOAL_G) == Holding(
        side=frozenset({"node-a2"}), workspace=frozenset({"node-a"})
    )


def test_a_record_carrying_a_member_unrenamed_passes_its_recorders_holding_down(
    origin_store: OriginStore, history: History
) -> None:
    """Ada's base is P3, P2's child; Dan's D is built on B2 and renames nothing,
    and Ada's no-op Pull of D recorded D's units at her own identities. B2's
    entry about P2 is in Bob's identities, read through D, which carries B2's
    members unrenamed, and so through Ada's row about D: Ada holds P2's
    members as P2 holds them, and X's A′ is compared with her A′ (fleet review
    r1 of F3, B1)."""
    trace = ThreeCollaborators(history)
    P3 = history.checkpoint(
        {"target-g": "G", "node-a": "a1", "node-a2": "b1", "node-m": "M"},
        provenance=[full(trace.P2)],
    )
    D = history.checkpoint(
        {"target-g": "G", "node-a": "b1", "node-a3": "a1", "node-n": "N"},
        provenance=[full(trace.B2)],
    )
    adas = decided(
        GOAL_G,
        "retained",
        substitution("node-a", "node-a2"),
        substitution("node-a3", "node-a"),
    )
    ada = draft(P3, pending(D, units=[adas]))

    assert set(recorded_dispositions(origin_store, ada, trace.X)) == {
        RecordedDisposition(source=trace.B1, recorded_in=trace.P2, disposition=trace.kept),
        RecordedDisposition(
            source=trace.P2,
            recorded_in=trace.B2,
            disposition=decided(
                GOAL_G,
                "retained",
                substitution("node-a", "node-a"),
                substitution("node-a2", "node-a2"),
            ),
        ),
    }
    assert recorded_dispositions(origin_store, draft(P3), trace.X) == (
        RecordedDisposition(source=trace.B1, recorded_in=trace.P2, disposition=trace.kept),
    )


def test_a_member_the_drafts_own_row_renamed_is_held_as_the_row_holds_it(
    origin_store: OriginStore, history: History
) -> None:
    """Hana and Eve each kept Carl's A both, as z and as y. Ada, based on H,
    pulled Fred's F, built on E with nothing renamed, and her row moved F's y
    onto her z. E's entry about C is in Eve's identities: F carries E's y
    unrenamed and Ada holds F's y as z, so she holds C's A as z whichever path
    she reads it through."""
    O = history.checkpoint({"target-g": "G", "node-a": "A"})
    C = history.checkpoint({"target-g": "G", "node-a": "A by C"}, provenance=[full(O)])
    hanas = decided(GOAL_G, "retained", substitution("node-a", "node-z"))
    H = history.checkpoint(
        {"target-g": "G", "node-a": "A by H", "node-z": "A by C"},
        provenance=[full(O), full(C, units=[hanas])],
    )
    eves = decided(GOAL_G, "retained", substitution("node-a", "node-y"))
    E = history.checkpoint(
        {"target-g": "G", "node-a": "A by E", "node-y": "A by C"},
        provenance=[full(O), full(C, units=[eves])],
    )
    F = history.checkpoint(
        {"target-g": "G", "node-a": "A by E", "node-y": "A by C", "node-f": "new"},
        provenance=[full(E)],
    )
    X = history.checkpoint(
        {"target-g": "G", "node-a": "A by E", "node-y": "A by C, revised"},
        provenance=[full(E)],
    )
    ada = draft(
        H,
        pending(F, units=[decided(GOAL_G, "retained", substitution("node-y", "node-z"))]),
    )
    held_as_z = decided(GOAL_G, "retained", substitution("node-a", "node-z"))

    assert set(recorded_dispositions(origin_store, ada, X)) == {
        RecordedDisposition(source=C, recorded_in=H, disposition=held_as_z),
        RecordedDisposition(source=C, recorded_in=E, disposition=held_as_z),
    }
    assert lineage_substitutions(origin_store, ada, X) == {
        C: (substitution("node-a", "node-y"),)
    }


def test_a_long_history_is_read_in_the_time_a_short_one_takes(
    origin_store: OriginStore, history: History
) -> None:
    """Two collaborators each pull the other's latest checkpoint 400 times,
    keeping both of one member each time, so every Pull records a
    substitution. Reading the records, the lineage and the held identities a
    Pull preview asks for, and asking how the workspace holds every member of
    every checkpoint, stays within a bound many times what it takes (a
    fraction of a second); reading every later record's whole lineage for each
    record took half a minute here (fleet review r1 of F3, S2)."""
    tips = [history.checkpoint({"target-g": "G", "node-r": "A"}, with_database=False)] * 2
    made = []
    for i in range(1, 401):
        mine, theirs = tips[i % 2], tips[1 - i % 2]
        provenance = [full(mine)]
        if theirs != mine:
            provenance.append(
                full(
                    theirs,
                    units=[decided(GOAL_G, "retained", substitution(f"node-m{i - 1}", f"node-k{i}"))],
                )
            )
        tips[i % 2] = history.checkpoint(
            {"target-g": "G", f"node-m{i}": "x"}, provenance=provenance, with_database=False
        )
        made.append((tips[i % 2], f"node-m{i}"))
    incoming = history.checkpoint(
        {"target-g": "G", "node-z": "B"}, provenance=[full(tips[1])], with_database=False
    )
    workspace = draft(tips[0])

    started = time.perf_counter()
    records = recorded_dispositions(origin_store, workspace, incoming)
    held = held_identities(origin_store, workspace, incoming)
    named = held.named
    holdings = [held.held(checkpoint, "node", member, GOAL_G) for checkpoint, member in made]
    elapsed = time.perf_counter() - started

    assert len(records) == 399
    # The workspace's own last checkpoint is not in the incoming's lineage.
    assert len(named) == 399 and [i for i, h in enumerate(holdings) if h is None] == [399]
    assert elapsed < 8.0, f"reading a 400-checkpoint history took {elapsed:.1f} s"


# --- a member a record makes a target without renaming it --------------------


def test_a_lineage_reads_a_member_nothing_renames_under_its_own_id(
    origin_store: OriginStore, history: History
) -> None:
    """E holds C's x as y; K took E, recording that E's w landed on y, and
    recorded nothing about E's y. K's y is read as E's y, so as C's x: an id
    is minted once, so a unit under the id it had is the same unit, and a
    second member landing on it takes nothing from that (sharing.md
    § `history.py`, "`y` itself where nothing between renames it")."""
    C = history.checkpoint({"target-g": "G", "node-x": "C's x"})
    E = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "C's x", "node-w": "E's w"},
        provenance=[full(C, units=[decided(GOAL_G, "retained", substitution("node-x", "node-y"))])],
    )
    K = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "E's w, aligned"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-w", "node-y"))])],
    )

    held = lineage_substitutions(origin_store, draft(C), K)

    assert ("node-x", "node-y") in [
        (event.source_ref, event.local_ref) for event in held.get(C, ())
    ]


def test_a_draft_reads_a_member_nothing_renames_under_its_own_id(
    origin_store: OriginStore, history: History
) -> None:
    """E holds C's x as m1; the draft's base R took E, recording that E's w
    landed on m1, and recorded nothing about E's m1. The workspace's m1 is read
    as E's m1, so a revision of C's x is paired with it (sharing.md
    § `history.py`, "a member no record naming E holds is held as itself")."""
    C = history.checkpoint({"target-g": "G", "node-x": "C's x"})
    E = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-m1": "C's x", "node-w": "E's w"},
        provenance=[full(C, units=[decided(GOAL_G, "retained", substitution("node-x", "node-m1"))])],
    )
    R = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-m1": "E's w, aligned"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-w", "node-m1"))])],
    )
    Y = history.checkpoint(
        {"target-g": "G", "node-x": "C's x, revised"}, provenance=[full(C)]
    )

    records = recorded_dispositions(origin_store, draft(R), Y)

    assert ("node-x", "node-m1") in [
        (event.source_ref, event.local_ref)
        for record in records
        if record.source == C
        for event in record.disposition.events
    ]


def test_a_member_one_path_makes_a_target_is_held_as_the_other_paths_hold_it(
    origin_store: OriginStore, history: History
) -> None:
    """E holds C's x as y. K took E, recording that E's w landed on y; R took
    E and kept E's y as z. T took K and R: the path through K carries E's y
    under no identity, the path through R carries it as z, so T holds C's x as
    z alone (sharing.md § `history.py`: an entry that makes a member a
    substitution's target without substituting it does not carry it)."""
    C = history.checkpoint({"target-g": "G", "node-x": "C's x"})
    E = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "C's x", "node-w": "E's w"},
        provenance=[full(C, units=[decided(GOAL_G, "retained", substitution("node-x", "node-y"))])],
    )
    K = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "E's w, aligned"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-w", "node-y"))])],
    )
    R = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "R's y", "node-w": "E's w",
         "node-z": "C's x"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-y", "node-z"))])],
    )
    T = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "E's w, aligned", "node-z": "C's x"},
        provenance=[full(K), full(R)],
    )

    held = lineage_substitutions(origin_store, draft(C), T)

    assert held == {C: (substitution("node-x", "node-z"),)}


def test_a_member_one_record_makes_a_target_is_held_as_the_other_records_hold_it(
    origin_store: OriginStore, history: History
) -> None:
    """The draft side of the lineage test above: the workspace is based on T,
    so K's and R's entries are the records naming E, and neither is ordered
    after the other. K's decides the Goal and makes E's y a target, so it does
    not hold E's y; R's holds it as z. E's entry about C is answered as the
    workspace holds E's y: C's x as z alone (sharing.md § `history.py`: a
    record that decides the member's unit holds every other member that no
    substitution of it targets under the member's own identity)."""
    C = history.checkpoint({"target-g": "G", "node-x": "C's x"})
    E = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "C's x", "node-w": "E's w"},
        provenance=[full(C, units=[decided(GOAL_G, "retained", substitution("node-x", "node-y"))])],
    )
    K = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "E's w, aligned"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-w", "node-y"))])],
    )
    R = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "R's y", "node-w": "E's w",
         "node-z": "C's x"},
        provenance=[full(E, units=[decided(GOAL_G, "retained", substitution("node-y", "node-z"))])],
    )
    T = history.checkpoint(
        {"target-g": "G", "node-x": "E's x", "node-y": "E's w, aligned", "node-z": "C's x"},
        provenance=[full(K), full(R)],
    )
    Y = history.checkpoint(
        {"target-g": "G", "node-x": "C's x, revised"}, provenance=[full(C)]
    )

    records = recorded_dispositions(origin_store, draft(T), Y)

    assert [
        (event.source_ref, event.local_ref)
        for record in records
        if record.source == C
        for event in record.disposition.events
    ] == [("node-x", "node-z")]


# --- a substitution's target under its own unit -----------------------------


def file_substitution(family: str, source_ref: str, local_ref: str) -> IdentityEvent:
    return IdentityEvent(
        kind="substitution", member_family=family, source_ref=source_ref, local_ref=local_ref
    )


def _events(records: Sequence[RecordedDisposition], source: str) -> list[tuple[str, str | None]]:
    return [
        (event.source_ref, event.local_ref)
        for record in records
        if record.source == source
        for event in record.disposition.events
    ]


def test_a_file_substitutions_target_is_read_under_its_own_unit(
    origin_store: OriginStore, history: History
) -> None:
    """Fay's F holds y. Dan's D kept both of F's y beside his own (`F.y →
    y_F8`, under the unit y). Ada's A took F and D: D's y_F8 aligned back onto
    her y (`D.y_F8 → y`, under the unit y_F8), and D's own y was declined. A
    file is its own contribution unit, so A's record about D's y_F8 is its
    record of the unit y_F8, and a workspace based on A holds F's y as y
    (sharing.md § `history.py`: the member a substitution names as its target
    lies under the target's own unit)."""
    y = file_unit("research_file", "write-up/y.tex")
    kept = file_unit("research_file", "write-up/y_ffffffff.tex")
    F = history.checkpoint({y.unit_id: "Fay's y"})
    D = history.checkpoint(
        {y.unit_id: "Dan's y", kept.unit_id: "Fay's y"},
        provenance=[
            full(F, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, kept.unit_id))])
        ],
    )
    A = history.checkpoint(
        {y.unit_id: "Fay's y"},
        provenance=[
            full(F),
            full(
                D,
                units=[
                    decided(y, "rejected"),
                    decided(kept, "retained", file_substitution("research_file", kept.unit_id, y.unit_id)),
                ],
            ),
        ],
    )
    F2 = history.checkpoint({y.unit_id: "Fay's y, revised"}, provenance=[full(F)])

    records = recorded_dispositions(origin_store, draft(A), F2)

    assert _events(records, F) == [(y.unit_id, y.unit_id)]


def test_a_later_decision_about_a_renamed_file_is_the_one_the_workspace_holds(
    origin_store: OriginStore, history: History
) -> None:
    """The file form of the renamed-member test above. The workspace kept Q1's
    a as a2, then pulled Q, which holds Q1's a as a4 (`Q1.a → a4`, under the
    unit a), and kept Q's a4 as a6 (under the unit a4). Q's a4 continues Q1's
    a across the rename, so the later decision replaces the earlier one: Q1's
    a is held as a6 (sharing.md § `history.py`: the replacement rule, each
    member under its unit)."""
    a, a2, a4, a6 = (
        file_unit("research_file", f"write-up/{name}.tex") for name in ("a", "a2", "a4", "a6")
    )
    O = history.checkpoint({a.unit_id: "a"})
    Q1 = history.checkpoint({a.unit_id: "a by Q1"}, provenance=[full(O)])
    Q = history.checkpoint(
        {a.unit_id: "a by Q", a4.unit_id: "a by Q1"},
        provenance=[
            full(O),
            full(Q1, units=[decided(a, "retained", file_substitution("research_file", a.unit_id, a4.unit_id))]),
        ],
    )
    Q2 = history.checkpoint({a.unit_id: "a by Q", a4.unit_id: "a by Q2"}, provenance=[full(Q)])
    first = decided(a, "retained", file_substitution("research_file", a.unit_id, a2.unit_id))
    second = decided(a4, "retained", file_substitution("research_file", a4.unit_id, a6.unit_id))
    workspace = draft(
        None,
        pending(Q1, units=[first], consideration_seq=1),
        pending(Q, units=[second], consideration_seq=2),
    )

    assert set(recorded_dispositions(origin_store, workspace, Q2)) == {
        RecordedDisposition(source=Q, recorded_in=None, disposition=second),
        RecordedDisposition(
            source=Q1,
            recorded_in=None,
            disposition=decided(a, "retained", file_substitution("research_file", a.unit_id, a6.unit_id)),
        ),
    }


def test_a_file_one_record_makes_a_target_is_held_as_the_other_records_hold_it(
    origin_store: OriginStore, history: History
) -> None:
    """The file form of the record-target test above. E holds C's x as y. K
    took E, aligning E's w onto y (under the unit w) and declining E's own y
    (the unit y, rejected); R took E and kept E's y as z. T took K and R. K's
    entry decides the unit y and its substitution targets y there, so it does
    not hold E's y; R's holds it as z. A workspace based on T holds C's x as z
    alone, as T's lineage does (sharing.md § `history.py`: a substitution
    targets a member under the unit the member is read in)."""
    x, y, w, z = (
        file_unit("research_file", f"write-up/{name}.tex") for name in ("x", "y", "w", "z")
    )
    C = history.checkpoint({x.unit_id: "C's x"})
    E = history.checkpoint(
        {x.unit_id: "E's x", y.unit_id: "C's x", w.unit_id: "E's w"},
        provenance=[full(C, units=[decided(x, "retained", file_substitution("research_file", x.unit_id, y.unit_id))])],
    )
    K = history.checkpoint(
        {x.unit_id: "E's x", y.unit_id: "E's w, aligned"},
        provenance=[
            full(
                E,
                units=[
                    decided(w, "retained", file_substitution("research_file", w.unit_id, y.unit_id)),
                    decided(y, "rejected"),
                ],
            )
        ],
    )
    R = history.checkpoint(
        {x.unit_id: "E's x", y.unit_id: "R's y", w.unit_id: "E's w", z.unit_id: "C's x"},
        provenance=[full(E, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, z.unit_id))])],
    )
    T = history.checkpoint(
        {x.unit_id: "E's x", y.unit_id: "E's w, aligned", z.unit_id: "C's x"},
        provenance=[full(K), full(R)],
    )
    Y = history.checkpoint({x.unit_id: "C's x, revised"}, provenance=[full(C)])

    records = recorded_dispositions(origin_store, draft(T), Y)

    assert _events(records, C) == [(x.unit_id, z.unit_id)]
    assert lineage_substitutions(origin_store, draft(C), T) == {
        C: (file_substitution("research_file", x.unit_id, z.unit_id),)
    }


def test_an_import_root_is_read_under_the_import_its_own_substitution_names(
    origin_store: OriginStore, history: History
) -> None:
    """Dan kept both of F's import (`F.imp-a → imp-b` and its root `F.r →
    r_F8`, both under the unit imp-a). Ada's A took F and D: D's imp-b aligned
    back onto imp-a and its root onto r, under the unit imp-b, and D's own
    imp-a was declined. The root D holds at r_F8 is imp-b's, so a workspace
    based on A holds F's import and its root as its own (sharing.md
    § `history.py`: an import's root lies under the import the same
    disposition substitutes the source's import to)."""
    imp_a, imp_b = "imp-aaaaaaaaaaaaaaaa", "imp-bbbbbbbbbbbbbbbb"
    root, renamed = "openphysics-imports/handout.pdf", "openphysics-imports/handout_ffffffff.pdf"
    unit_a, unit_b = UnitRef("imported_material", imp_a), UnitRef("imported_material", imp_b)

    def moved(source_ref: str, local_ref: str) -> IdentityEvent:
        return file_substitution("imported_material", source_ref, local_ref)

    F = history.checkpoint({imp_a: "Fay's handout"})
    D = history.checkpoint(
        {imp_a: "Dan's handout", imp_b: "Fay's handout"},
        provenance=[full(F, units=[decided(unit_a, "retained", moved(imp_a, imp_b), moved(root, renamed))])],
    )
    A = history.checkpoint(
        {imp_a: "Fay's handout"},
        provenance=[
            full(F),
            full(
                D,
                units=[
                    decided(unit_a, "rejected"),
                    decided(unit_b, "retained", moved(imp_b, imp_a), moved(renamed, root)),
                ],
            ),
        ],
    )
    F2 = history.checkpoint({imp_a: "Fay's handout, revised"}, provenance=[full(F)])

    records = recorded_dispositions(origin_store, draft(A), F2)

    assert _events(records, F) == [(imp_a, imp_a), (root, root)]


def test_a_targets_own_unit_is_read_on_into_the_next_recorder(
    origin_store: OriginStore, history: History
) -> None:
    """Dan's D kept both of F's y (`F.y → y_F8`). Ada's X took F and D,
    aligning D's y_F8 onto her y (under the unit y_F8). Bob's B took X and kept
    both of X's y beside his own (`X.y → q`, under the unit y). X's y is read
    under its own unit at X, so a workspace based on B holds F's y as q, Bob's
    copy of it (sharing.md § `history.py`: each record read through its
    recorder in turn, a substitution's target under its own unit)."""
    y, kept, q = (
        file_unit("research_file", f"write-up/{name}.tex") for name in ("y", "y_ffffffff", "y_bbbbbbbb")
    )
    F = history.checkpoint({y.unit_id: "Fay's y"})
    D = history.checkpoint(
        {y.unit_id: "Dan's y", kept.unit_id: "Fay's y"},
        provenance=[
            full(F, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, kept.unit_id))])
        ],
    )
    X = history.checkpoint(
        {y.unit_id: "Fay's y"},
        provenance=[
            full(F),
            full(
                D,
                units=[
                    decided(y, "rejected"),
                    decided(kept, "retained", file_substitution("research_file", kept.unit_id, y.unit_id)),
                ],
            ),
        ],
    )
    B = history.checkpoint(
        {y.unit_id: "Bob's y", q.unit_id: "Fay's y"},
        provenance=[
            full(X, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, q.unit_id))])
        ],
    )
    F2 = history.checkpoint({y.unit_id: "Fay's y, revised"}, provenance=[full(F)])

    records = recorded_dispositions(origin_store, draft(B), F2)

    assert _events(records, F) == [(y.unit_id, q.unit_id)]


_ANCHORS = {
    "project": FileAnchor(kind="project"),
    "working_dir": FileAnchor(kind="working_dir", target="target-g", revision=1, dir="code"),
    "paper_dir": FileAnchor(kind="paper_dir", paper="doi:10.1000/xyz"),
}


@pytest.mark.parametrize(
    ("family", "target", "source_unit", "events", "expected"),
    [
        pytest.param(
            "research_file", file_unit_id(_ANCHORS["project"], "write-up/y_ffffffff.tex"),
            file_unit("research_file", "write-up/y.tex"), (),
            file_unit("research_file", "write-up/y_ffffffff.tex"), id="project-file",
        ),
        pytest.param(
            "user_note_file", file_unit_id(_ANCHORS["project"], "user-notes/n_ffffffff.md"),
            file_unit("user_note_file", "user-notes/n.md"), (),
            file_unit("user_note_file", "user-notes/n_ffffffff.md"), id="user-note",
        ),
        pytest.param(
            "research_file", file_unit_id(_ANCHORS["working_dir"], "solver_ffffffff.py"),
            GOAL_H, (), GOAL_G, id="working-dir-file",
        ),
        pytest.param(
            "research_file", file_unit_id(_ANCHORS["paper_dir"], "notes_ffffffff.md"),
            UnitRef("restricted_literature_entry", "arxiv:2401.00001"), (),
            UnitRef("restricted_literature_entry", "doi:10.1000/xyz"), id="paper-dir-file",
        ),
        pytest.param(
            "record_directory", ".openphysics/record/round-1_ffffffff",
            UnitRef("record_directory", ".openphysics/record/round-1"), (),
            UnitRef("record_directory", ".openphysics/record/round-1_ffffffff"), id="record-directory",
        ),
        pytest.param(
            "record_directory",
            file_unit_id(_ANCHORS["project"], ".openphysics/record/round-1_ffffffff/r_.md"),
            UnitRef("record_directory", ".openphysics/record/round-1"),
            (file_substitution(
                "record_directory", ".openphysics/record/round-1", ".openphysics/record/round-1_ffffffff"
            ),),
            UnitRef("record_directory", ".openphysics/record/round-1_ffffffff"),
            id="file-placed-in-a-renamed-record-directory",
        ),
        pytest.param(
            "record_directory",
            file_unit_id(_ANCHORS["project"], ".openphysics/record/round-1/r_.md"),
            UnitRef("record_directory", ".openphysics/record/round-1"), (),
            UnitRef("record_directory", ".openphysics/record/round-1"),
            id="file-placed-in-a-record-directory",
        ),
        pytest.param(
            "imported_material", "imp-bbbbbbbbbbbbbbbb",
            UnitRef("imported_material", "imp-aaaaaaaaaaaaaaaa"), (),
            UnitRef("imported_material", "imp-bbbbbbbbbbbbbbbb"), id="import",
        ),
        pytest.param(
            "imported_material", "openphysics-imports/handout_ffffffff.pdf",
            UnitRef("imported_material", "imp-aaaaaaaaaaaaaaaa"),
            (file_substitution("imported_material", "imp-aaaaaaaaaaaaaaaa", "imp-bbbbbbbbbbbbbbbb"),),
            UnitRef("imported_material", "imp-bbbbbbbbbbbbbbbb"), id="root-of-a-kept-import",
        ),
        pytest.param(
            "imported_material", "openphysics-imports/handout_ffffffff.pdf",
            UnitRef("imported_material", "imp-aaaaaaaaaaaaaaaa"), (),
            UnitRef("imported_material", "imp-aaaaaaaaaaaaaaaa"), id="root-moved-alone",
        ),
        pytest.param("node", "node-b", GOAL_G, (), GOAL_G, id="node"),
        pytest.param("stage", "stage-b", GOAL_G, (), GOAL_G, id="stage"),
    ],
)
def test_a_substitutions_target_is_read_under_the_unit_its_identity_names(
    family: str,
    target: str,
    source_unit: UnitRef,
    events: tuple[IdentityEvent, ...],
    expected: UnitRef,
) -> None:
    """sharing.md § `history.py`: the member a substitution names as its target
    lies under the target's own unit, read from its identity where that names
    it, and the source's unit stands in elsewhere."""
    from openphysics.sharing.history import target_unit

    event = file_substitution(family, "the source", target)
    disposition = decided(source_unit, "retained", *events, event)

    assert target_unit(event, disposition) == expected


# --- how a side and the workspace hold each member (held_identities) --------


def test_a_member_the_workspace_holds_as_itself_is_answered_beside_a_renamed_one(
    origin_store: OriginStore, history: History
) -> None:
    """Ada publishes O with y. Dan, holding his own y, keeps both of O's (`O.y
    → y_O8`), revises his copy and publishes D. Ada revises y and publishes P,
    her base, then pulls D, keeping both of Dan's own y (`D.y → y_D8`) and of
    his revision, which aligned onto her y (`D.y_O8 → y_O8_D8`). Bob publishes
    X from P. X holds O's y and P's y as y; Ada holds O's y as y_O8_D8, through
    Dan's record and her row, and P's y as itself: both are answered, so X's y
    reaches two of her identities (sharing.md § `history.py`, `held_identities`;
    § Default treatment)."""
    y, y_o, y_d, y_od = (
        file_unit("research_file", f"write-up/{name}.tex")
        for name in ("y", "y_aaaaaaaa", "y_dddddddd", "y_aaaaaaaa_dddddddd")
    )
    O = history.checkpoint({y.unit_id: "y0"})
    D = history.checkpoint(
        {y.unit_id: "Dan's y", y_o.unit_id: "Dan's revision of y0"},
        provenance=[
            full(O, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, y_o.unit_id))])
        ],
    )
    P = history.checkpoint({y.unit_id: "Ada's y1"}, provenance=[full(O)])
    X = history.checkpoint({y.unit_id: "Bob's revision of Ada's y1"}, provenance=[full(P)])
    ada = draft(
        P,
        pending(
            D,
            units=[
                decided(y, "retained", file_substitution("research_file", y.unit_id, y_d.unit_id)),
                decided(y_o, "retained", file_substitution("research_file", y_o.unit_id, y_od.unit_id)),
            ],
        ),
    )

    held = held_identities(origin_store, ada, X)

    assert held.named == {
        (O, "research_file", y.unit_id): Holding(
            side=frozenset({y.unit_id}), workspace=frozenset({y_od.unit_id})
        )
    }
    assert held.held(P, "research_file", y.unit_id, y) == Holding(
        side=frozenset({y.unit_id}), workspace=frozenset({y.unit_id})
    )
    assert held.held(D, "research_file", y.unit_id, y) is None
    assert lineage_substitutions(origin_store, ada, X) == {}


def test_a_member_no_record_substitutes_is_held_as_the_drafts_history_holds_it(
    origin_store: OriginStore, history: History
) -> None:
    """Ada publishes C with y; Bob publishes R from C, carrying C's y as
    itself. Dan, holding his own y, pulls R and keeps both (`R.y → y_R8`).
    Carl, holding his own y, keeps both of C's (`C.y → y_C8`) and publishes S.
    No record Dan's draft answers for S substitutes C's y, and Dan holds it as
    y_R8 through R's entry and his row: S's y_C8 continues it (sharing.md
    § `history.py`, `held_identities`)."""
    y, y_r, y_c = (
        file_unit("research_file", f"write-up/{name}.tex")
        for name in ("y", "y_bbbbbbbb", "y_cccccccc")
    )
    C = history.checkpoint({y.unit_id: "y0"})
    R = history.checkpoint({y.unit_id: "y0"}, provenance=[full(C)])
    S = history.checkpoint(
        {y.unit_id: "Carl's y", y_c.unit_id: "Ada's y, revised by Carl"},
        provenance=[
            full(C, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, y_c.unit_id))])
        ],
    )
    dan = draft(
        None,
        pending(R, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, y_r.unit_id))]),
    )

    held = held_identities(origin_store, dan, S)

    assert recorded_dispositions(origin_store, dan, S) == ()
    assert held.named == {
        (C, "research_file", y.unit_id): Holding(
            side=frozenset({y_c.unit_id}), workspace=frozenset({y_r.unit_id})
        )
    }
    assert lineage_substitutions(origin_store, dan, S) == {
        C: (file_substitution("research_file", y.unit_id, y_c.unit_id),)
    }


def test_a_member_a_lineage_substitution_names_and_the_side_holds_as_itself_is_named(
    origin_store: OriginStore, history: History
) -> None:
    """Walk seed 2071's fifteenth preview (units/f18.md). Ada publishes R with y;
    Bob publishes B from R and moves back to R. Dan keeps both of R's y (`R.y →
    y_R8`) and publishes D. Bob pulls D, keeping D's y as it stands and removing
    D's `y_R8`. Ada pulls D, keeping both of Dan's own y (`D.y → y_D8`) and
    aligning his copy back onto her y (`D.y_R8 → y`), and publishes A. Dan's
    entry names R's y, which A holds as itself along both of its paths: it is
    named, held by A and by Bob's base as y (sharing.md § `history.py`:
    `named` holds every member a substitution names)."""
    y, y_r, y_d = (
        file_unit("research_file", f"write-up/{name}.tex")
        for name in ("y", "y_rrrrrrrr", "y_dddddddd")
    )
    R = history.checkpoint({y.unit_id: "y0"})
    B = history.checkpoint({y.unit_id: "y0"}, provenance=[full(R)])
    D = history.checkpoint(
        {y.unit_id: "Dan's y", y_r.unit_id: "y0"},
        provenance=[
            full(R, units=[decided(y, "retained", file_substitution("research_file", y.unit_id, y_r.unit_id))])
        ],
    )
    A = history.checkpoint(
        {y.unit_id: "Ada's y", y_d.unit_id: "Ada's revision of Dan's y"},
        provenance=[
            full(R),
            full(
                D,
                units=[
                    decided(y, "retained", file_substitution("research_file", y.unit_id, y_d.unit_id)),
                    decided(y_r, "retained", file_substitution("research_file", y_r.unit_id, y.unit_id)),
                ],
            ),
            full(B),
        ],
    )
    removed = IdentityEvent(
        kind="removal", member_family="research_file", source_ref=y_r.unit_id, decision="deleted"
    )
    bob = draft(
        R,
        pending(D, units=[decided(y, "retained"), decided(y_r, "retained", removed)]),
        pending(B, "units", units=[decided(y_r, "retained", removed)], consideration_seq=1),
    )

    held = held_identities(origin_store, bob, A)

    assert held.named == {
        (R, "research_file", y.unit_id): Holding(
            side=frozenset({y.unit_id}), workspace=frozenset({y.unit_id})
        ),
        (D, "research_file", y.unit_id): Holding(
            side=frozenset({y_d.unit_id}), workspace=frozenset({y.unit_id})
        ),
        (D, "research_file", y_r.unit_id): Holding(
            side=frozenset({y.unit_id}), workspace=frozenset({y_r.unit_id})
        ),
    }


# --- what one reading of a history keeps ---------------------------------------


def test_whether_an_entry_carries_a_unit_is_what_a_coverage_of_it_passes_on() -> None:
    """`_carries(entry, unit)` is what a coverage of the unit alone passes on
    through the entry (`_Coverage.through`), over `full` and `units` entries and
    merged entries whose considered role is `full`, `units` or of no kind (a
    shape built by hand), over scopes that hold the unit's key, that do not, and
    the empty one, for units of families with a scope key and without."""
    note = UnitRef("user_note_file", file_unit_id(FileAnchor(kind="project"), "user-notes/a.md"))
    units = (
        GOAL_G,
        file_unit("research_file", "write-up/a.tex"),
        note,
        UnitRef("restricted_literature_entry", "doi:10.1000/a"),
    )
    other = UnitRef("user_note_file", file_unit_id(FileAnchor(kind="project"), "user-notes/b.md"))
    scopes = ((), ("user_notes",), ("restricted_literature",), ("restricted_literature", "user_notes"), ("presentation",))
    source = "a" * 64
    compared = 0
    for unit in units:
        listings = ((), (unit,), (other,), (unit, other))
        entries = [
            ProvenanceEntry(source=source, kind=kind, scope=scope, units=tuple(decided(u) for u in listed))  # type: ignore[arg-type]
            for kind, scope, listed in itertools.product(("full", "units"), scopes, listings)
        ] + [
            ProvenanceEntry(
                source=source,
                kind="full",
                scope=tuple(sorted(set(adopted) | set(considered_scope or ()))),  # type: ignore[arg-type]
                units=tuple(decided(u) for u in listed),
                order=1,
                adopted_scope=adopted,  # type: ignore[arg-type]
                considered_scope=considered_scope,  # type: ignore[arg-type]
                considered_kind=considered_kind,  # type: ignore[arg-type]
            )
            for adopted, considered_kind, considered_scope, listed in itertools.product(
                scopes, ("full", "units", None), (None, *scopes), listings
            )
        ]
        for entry in entries:
            expected = history_module._coverage(None, (unit,)).through(entry).covers(unit)
            assert history_module._carries(entry, unit) is expected, (entry, unit)
            compared += 1
    assert compared == 4 * (2 * 5 * 4 + 5 * 3 * 6 * 4)


def test_a_walk_is_kept_by_its_seeds_their_coverages_and_what_it_sets_aside(
    origin_store: OriginStore, example: DesignExample
) -> None:
    """On one `_History`, `_propagate` answers what a fresh `_propagate_walk`
    answers for the same call, each mapping in the same order, and the same
    call again answers the walk it kept: the same seeds under two set-asides,
    one checkpoint seeded with two coverages, and the same seeds in two orders
    are each walked for themselves. A kept walk's mappings are read-only."""
    reading = history_module._History(origin_store)
    whole = history_module._whole(())
    goal = history_module._coverage(None, (GOAL_G,))
    calls = [
        ({example.M: whole}, frozenset()),
        ({example.M: whole}, frozenset({example.P})),
        ({example.M: goal}, frozenset()),
        ({example.P: whole, example.Q2: whole}, frozenset()),
        ({example.Q2: whole, example.P: whole}, frozenset()),
    ]
    kept = []
    for seeds, set_aside in calls:
        answer = history_module._propagate(reading, seeds, set_aside=set_aside)
        fresh = history_module._propagate_walk(reading, seeds, set_aside=set_aside)
        assert [list(walked.items()) for walked in answer] == [
            list(walked.items()) for walked in fresh
        ], (seeds, set_aside)
        kept.append(answer)
    assert len({tuple(tuple(walked.items()) for walked in answer) for answer in kept}) == len(calls)
    for (seeds, set_aside), answer in zip(calls, kept):
        assert history_module._propagate(reading, dict(seeds), set_aside=set_aside) is answer
        for walked in answer:
            with pytest.raises(TypeError):
                walked[example.O] = whole  # type: ignore[index]


def test_a_recorded_miss_stays_with_its_reading_once_the_manifest_has_arrived(
    origin_store: OriginStore, history: History
) -> None:
    """A reading walks C while its source T has not arrived: T is recorded as
    missing and the walk stops there. T arrives. `selected` reads it and
    returns the read, and the reading keeps its miss: the same seeds answer
    the very walk that was kept, and its check refuses, naming T. A new
    reading reads T and walks on to T's own source."""
    root = history.checkpoint({})
    t = history.checkpoint({}, provenance=[full(root)])
    c = history.checkpoint({}, provenance=[full(t)])
    reading = history_module._History(origin_store)
    seeds = {c: history_module._whole(())}
    with _moved_away(origin_store, t):
        before = history_module._propagate(reading, seeds)
    assert reading.missing == {t} and t in before[0] and root not in before[0]

    assert reading.selected(t).provenance == (full(root),)
    assert reading._reads[t] is None and reading.missing == {t}
    assert history_module._propagate(reading, seeds) is before
    with pytest.raises(CheckpointIncompleteError, match=t[:12]):
        reading.require_arrived()

    fresh = history_module._History(origin_store)
    assert root in history_module._propagate(fresh, seeds)[0]
    fresh.require_arrived()


# --- the answers of one step, read together and each alone --------------------

#: A question of one step's answers: the answer's place in the step, the
#: checkpoint whose `before_consideration` view is asked (None for the answer
#: itself), and `held`'s arguments (None for `named`).
Question = tuple[int, str | None, tuple[str, str, str, UnitRef] | None]


def _outcome(ask: Callable[[], Any]) -> tuple[Any, ...]:
    """What a question answers, or the class and message of what it raises."""
    try:
        return ("answered", ask())
    except Exception as exc:
        return ("raised", type(exc), str(exc))


def _ask(answers: Sequence[Any], question: Question) -> Any:
    place, view, member = question
    answer = answers[place]
    if view is not None:
        answer = answer.before_consideration(view)
    return dict(answer.named) if member is None else answer.held(*member)


def _compare_step(
    origin: OriginStore, draft: OriginDraft, asked: Sequence[str], questions: Sequence[Question]
) -> list[tuple[Any, ...]]:
    """Build a step's answers each over a reading of its own, as
    `held_identities` builds one, and as `held_identities_for` builds them,
    and ask both the same questions in the same order: the buildings and every
    question answer the same, or raise the same error with the same message,
    the list stopping at its first error. The outcomes, the buildings' first."""
    own: list[Any] = []
    built: tuple[Any, ...] = ("answered", None)
    for checkpoint in asked:
        outcome = _outcome(lambda checkpoint=checkpoint: held_identities(origin, draft, checkpoint))
        if outcome[0] == "raised":
            built = outcome
            break
        own.append(outcome[1])
    step = _outcome(lambda: history_module.held_identities_for(origin, draft, asked))
    if built[0] == "raised" or step[0] == "raised":
        assert step == built
        return [built]
    assert list(step[1]) == list(asked)
    shared = list(step[1].values())
    outcomes = [built]
    for question in questions:
        answer = _outcome(lambda: _ask(own, question))
        assert _outcome(lambda: _ask(shared, question)) == answer, question
        outcomes.append(answer)
        if answer[0] == "raised":
            break
    return outcomes


def _questions(
    asked: Sequence[str], views: Sequence[str], members: Sequence[tuple[str, str, str, UnitRef]]
) -> list[Question]:
    """For each answer in the step's order: `named`, `held` for every member,
    and each view's `named` and `held` for every member."""
    questions: list[Question] = []
    for place in range(len(asked)):
        questions.append((place, None, None))
        questions.extend((place, None, member) for member in members)
        for view in views:
            questions.append((place, view, None))
            questions.extend((place, view, member) for member in members)
    return questions


def _ask_every_way(
    origin: OriginStore,
    draft: OriginDraft,
    asked: Sequence[str],
    views: Sequence[str],
    members: Sequence[tuple[str, str, str, UnitRef]],
    *,
    paired: Callable[[Question], bool] = lambda question: question[1] is None and question[2] is None,
) -> list[tuple[Any, ...]]:
    """`_compare_step` over the whole list of `_questions`, then over each
    pair of the questions ``paired`` picks that are on two answers, in both
    orders, each pair on answers built afresh: by default each answer's
    `named`. The whole list's outcomes."""
    questions = _questions(asked, views, members)
    outcomes = _compare_step(origin, draft, asked, questions)
    pool = [question for question in questions if paired(question)]
    for first, second in itertools.permutations(pool, 2):
        if first[0] != second[0]:
            _compare_step(origin, draft, asked, [first, second])
    return outcomes


def _members(
    origin: OriginStore, checkpoints: Sequence[str], draft: OriginDraft
) -> list[tuple[str, str, str, UnitRef]]:
    """Every member an identity event of these checkpoints' entries, or of the
    draft's rows, names, each under the unit it lies under where it is named,
    and in each checkpoint a member nothing names."""
    found: dict[tuple[str, str, str, UnitRef], None] = {}
    named = [
        (checkpoint, entry.source, entry.units)
        for checkpoint in checkpoints
        for entry in origin.read_checkpoint(checkpoint).manifest.provenance
    ] + [(None, row.source_checkpoint, row.units) for row in draft.pending_sources]
    for recorder, source, dispositions in named:
        for disposition in dispositions:
            for event in disposition.events:
                found[(source, event.member_family, event.source_ref, disposition.unit)] = None
                if recorder is not None and event.local_ref:
                    target = history_module.target_unit(event, disposition)
                    found[(recorder, event.member_family, event.local_ref, target)] = None
    for checkpoint in checkpoints:
        found[(checkpoint, "node", "node-nothing-names", GOAL_G)] = None
    return list(found)


@contextlib.contextmanager
def _moved_away(origin: OriginStore, *checkpoints: str) -> Iterator[None]:
    """The checkpoints' manifests moved out of their place for the block."""
    paths = [origin.checkpoint_path(checkpoint) for checkpoint in checkpoints]
    for path in paths:
        path.rename(path.with_name("checkpoint.json.away"))
    try:
        yield
    finally:
        for path in paths:
            path.with_name("checkpoint.json.away").rename(path)


def _sides(origin: OriginStore, draft: OriginDraft, incoming: str) -> list[str]:
    """The checkpoints a Pull preview of ``incoming`` aligns: it and each its
    comparison names."""
    comparison = comparison_states(origin, draft, incoming)
    return list(dict.fromkeys([incoming, *operations._named(comparison)]))


def _whole_histories(history: History) -> list[tuple[OriginDraft, str, list[str]]]:
    """Each fixture's draft, the checkpoint it pulls, and every checkpoint of
    its history."""
    design = DesignExample(history)
    chain = KeptBothChain(history)
    three = ThreeCollaborators(history)
    section = Section11(history)
    return [
        (draft(design.M), design.Q2, [design.O, design.P, design.Q, design.M, design.Q2]),
        (
            draft(design.P, pending(design.Q, units=[design.kept_both], consideration_seq=1)),
            design.Q2,
            [design.O, design.P, design.Q, design.M, design.Q2],
        ),
        (draft(chain.M1), chain.Q2, [chain.O, chain.P1, chain.Q1, chain.M1, chain.Q, chain.Q2]),
        (draft(three.B2), three.X, [three.P0, three.P1, three.B1, three.P2, three.B2, three.X]),
        (draft(section.Q, pending(section.R)), section.S, [section.P, section.Q, section.R, section.S]),
    ]


@pytest.mark.parametrize("case", range(5))
def test_the_answers_of_a_step_answer_as_each_alone_over_a_whole_history_and_each_manifest_moved_away(
    origin_store: OriginStore, history: History, case: int
) -> None:
    """Over the fixtures' histories, whole and with each manifest moved away in
    turn, `held_identities_for` answers every question as `held_identities`
    answers it for each checkpoint, and raises where it raises."""
    workspace, incoming, checkpoints = _whole_histories(history)[case]
    asked = _sides(origin_store, workspace, incoming)
    members = _members(origin_store, checkpoints, workspace)
    _ask_every_way(origin_store, workspace, asked, checkpoints, members)
    for checkpoint in checkpoints:
        with _moved_away(origin_store, checkpoint):
            _ask_every_way(origin_store, workspace, asked, checkpoints, members)


def _file(name: int | str) -> UnitRef:
    return file_unit("research_file", f"write-up/f{name}.tex")


def _renamed(source: int | str, target: int | str) -> IdentityEvent:
    return file_substitution("research_file", _file(source).unit_id, _file(target).unit_id)


def _six_checkpoints(history: History) -> tuple[OriginDraft, list[str]]:
    """C0, C1, C2, C3, C4 and C6, and a draft based on C3 with C6 pending as
    a `units` row that covers its `f1` alone, so no coverage walk reaches C4.
    The draft and the six checkpoints in that order."""
    c0 = history.checkpoint({})
    c1 = history.checkpoint(
        {}, provenance=[replace(full(c0, units=[decided(_file(4), "retained", _renamed(4, 2))]), order=1)]
    )
    c2 = history.checkpoint({}, provenance=[full(c1)])
    c3 = history.checkpoint(
        {},
        provenance=[
            replace(carried(c2, [decided(_file(3), "retained", _renamed(3, 4))]), order=2),
            replace(
                carried(
                    c0,
                    [
                        decided(_file(0), "retained", _renamed(0, 2)),
                        decided(_file(3), "rejected", _renamed(3, 4)),
                        decided(_file(4), "rejected", _renamed(4, 0)),
                    ],
                ),
                order=1,
            ),
        ],
    )
    c4 = history.checkpoint({})
    c6 = history.checkpoint(
        {},
        provenance=[
            replace(
                carried(
                    c4,
                    [
                        decided(GOAL_G, "retained", substitution("node-b", "node-f")),
                        decided(_file(3), "retained", _renamed(3, 1)),
                    ],
                ),
                order=1,
            ),
            full(c0),
            replace(carried(c3, []), order=2),
        ],
    )
    workspace = draft(
        c3,
        pending(c6, "units", units=[decided(_file(1), "retained", _renamed(1, 2))], consideration_seq=2),
    )
    return workspace, [c0, c1, c2, c3, c4, c6]


def test_a_question_that_reads_past_its_answers_last_check_refuses_by_its_own_check_and_the_other_answer_answers(
    origin_store: OriginStore, history: History
) -> None:
    """Six checkpoints, C4's manifest moved away. C6's `units` row covers its
    `f1` alone, so no coverage walk reaches C4, and both answers build. A
    `held` on the answer for C3 follows C6's entry through its rename of `f3`
    to `f1` and reads C4, after that answer's last arrival check before the
    composition: the check that ends the question refuses, naming C4, and so
    does every later question of that answer. A `held` on the answer for C0,
    over its own reading, which has met nothing missing, answers. Each refuses
    or answers as each answer does alone."""
    workspace, checkpoints = _six_checkpoints(history)
    c0, _, _, c3, c4, _ = checkpoints
    members = [(checkpoint, "research_file", _file(k).unit_id, _file(k)) for checkpoint in (c0, c3) for k in range(5)]
    with _moved_away(origin_store, c4):
        for k in range(5):
            outcomes = _compare_step(
                origin_store,
                workspace,
                [c0, c3],
                [(1, None, (c3, "research_file", _file(k).unit_id, _file(k)))],
            )
            assert outcomes[0][0] == "answered"
            assert outcomes[1][:2] == ("raised", CheckpointIncompleteError) and c4[:12] in outcomes[1][2]
        answers = history_module.held_identities_for(origin_store, workspace, [c0, c3])
        for k in range(5):
            with pytest.raises(CheckpointIncompleteError, match=c4[:12]):
                answers[c3].held(c3, "research_file", _file(k).unit_id, _file(k))
            assert answers[c0].held(c0, "research_file", _file(1).unit_id, _file(1)) is not None
        _ask_every_way(origin_store, workspace, [c0, c3], checkpoints, members)
    _ask_every_way(origin_store, workspace, [c0, c3], checkpoints, members)


def test_a_read_one_answers_building_makes_past_its_last_check_refuses_that_building_and_the_other_answer_builds(
    origin_store: OriginStore, history: History
) -> None:
    """Six checkpoints, T's manifest moved away. Building the answer for R3,
    `_records` follows S's rename of `x` to `y` from R1's event and reads T
    after its last arrival check, R2's event on `x` allowing it: the check
    that ends the building refuses, naming T, and so does the step. The answer
    for W, over its own reading, has met nothing missing: it builds and
    answers `named`."""
    x, y, z, q = (file_unit("research_file", f"write-up/{name}.tex") for name in "xyzq")

    def moved(source: UnitRef, target: UnitRef) -> UnitDisposition:
        return decided(source, "retained", file_substitution("research_file", source.unit_id, target.unit_id))

    t = history.checkpoint({})
    s = history.checkpoint({}, provenance=[replace(carried(t, [moved(x, y)]), order=1)])
    w = history.checkpoint({})
    r1 = history.checkpoint({}, provenance=[replace(carried(s, [moved(y, z)]), order=1)])
    r2 = history.checkpoint({}, provenance=[replace(carried(w, [moved(x, q)]), order=1)])
    r3 = history.checkpoint({}, provenance=[full(r1), replace(full(r2), order=1)])
    workspace = draft(r3)
    checkpoints = [t, s, w, r1, r2, r3]
    members = _members(origin_store, checkpoints, workspace)
    with _moved_away(origin_store, t):
        outcomes = _compare_step(origin_store, workspace, [r3, w], [(0, None, None), (1, None, None)])
        assert len(outcomes) == 1
        assert outcomes[0][:2] == ("raised", CheckpointIncompleteError) and t[:12] in outcomes[0][2]
        outcomes = _compare_step(origin_store, workspace, [w], [(0, None, None)])
        assert [outcome[0] for outcome in outcomes] == ["answered"] * 2
        _ask_every_way(origin_store, workspace, [r3, w], checkpoints, members)
    _ask_every_way(origin_store, workspace, [r3, w], checkpoints, members)


def test_a_building_that_reads_past_its_last_check_refuses_where_its_own_answer_refuses(
    origin_store: OriginStore, history: History
) -> None:
    """T's manifest moved away. Building the answer for I1, and the one for
    I2, `_records` follows S's `y_1`, which R's and W's events name, back
    through S's rename of `y` to `y_1` and reads T after the building's last
    arrival check before the composition: the check that ends each building
    refuses, naming T, and the step refuses as the answer for I1 does
    alone."""
    y, y1, y2, y3, y8, y9 = (
        file_unit("research_file", f"write-up/{name}.tex") for name in ("y", "y_1", "y_2", "y_3", "y_8", "y_9")
    )

    def moved(source: UnitRef, target: UnitRef) -> UnitDisposition:
        return decided(source, "retained", file_substitution("research_file", source.unit_id, target.unit_id))

    t = history.checkpoint({})
    s = history.checkpoint({}, provenance=[carried(t, [moved(y, y1)])])
    s3 = history.checkpoint({}, provenance=[full(s)])
    s2 = history.checkpoint({})
    r = history.checkpoint(
        {},
        provenance=[replace(carried(s, [moved(y1, y8)]), order=1), replace(carried(s3, [moved(y1, y9)]), order=2)],
    )
    q = history.checkpoint({}, provenance=[full(r)])
    w = history.checkpoint(
        {},
        provenance=[replace(carried(s, [moved(y1, y2)]), order=1), replace(carried(s2, [moved(y, y3)]), order=2)],
    )
    i1 = history.checkpoint({}, provenance=[carried(s, [decided(y1)]), carried(s2, [decided(y)])])
    i2 = history.checkpoint({}, provenance=[carried(s, [decided(y1)]), carried(s2, [decided(y)])])
    workspace = draft(q, pending(w))
    checkpoints = [t, s, s3, s2, r, q, w, i1, i2]
    members = _members(origin_store, checkpoints, workspace)
    with _moved_away(origin_store, t):
        for asked in ([i1, i2], [i2]):
            outcomes = _compare_step(origin_store, workspace, asked, [(0, None, None)])
            assert len(outcomes) == 1
            assert outcomes[0][:2] == ("raised", CheckpointIncompleteError) and t[:12] in outcomes[0][2]
        _ask_every_way(origin_store, workspace, [i1, i2], checkpoints, members)
    _ask_every_way(origin_store, workspace, [i1, i2], checkpoints, members)


def test_the_answers_of_a_step_answer_as_each_alone_over_twelve_rounds_kept_both(
    twelve_rounds: Any,
) -> None:
    """The step of the next Pull preview after twelve rounds of keep-both
    Pulls, whole and with each manifest moved away in turn."""
    origin = twelve_rounds.share.origin
    workspace = twelve_rounds.share.draft(twelve_rounds.puller)
    asked = _sides(origin, workspace, twelve_rounds.newest)
    checkpoints = list(origin.list_checkpoint_ids())
    members = _members(origin, checkpoints, workspace)
    views = list(dict.fromkeys([*asked, workspace.base_checkpoint, *(row.source_checkpoint for row in workspace.pending_sources)]))
    outcomes = _ask_every_way(origin, workspace, asked, views, members)
    assert len(asked) > 1 and len(outcomes) == 1 + len(_questions(asked, views, members))
    assert all(outcome[0] == "answered" for outcome in outcomes)
    assert any(outcome[1] for outcome in outcomes[1:] if isinstance(outcome[1], dict))
    for checkpoint in checkpoints:
        with _moved_away(origin, checkpoint):
            _ask_every_way(origin, workspace, asked, views, members)


@pytest.mark.parametrize("case", range(6))
def test_where_the_whole_history_reads_a_step_shares_one_reading_holding_all_it_reads(
    origin_store: OriginStore, history: History, monkeypatch: pytest.MonkeyPatch, case: int
) -> None:
    """The answers of a step whose every manifest reads are over one
    `_History`; from the step's start, as its answers are built and asked
    every question of the step's list, no reading is asked for a checkpoint
    it does not hold, and the reading records nothing missing. The cases are
    the fixtures' histories and the six checkpoints, whole."""
    if case < 5:
        workspace, incoming, checkpoints = _whole_histories(history)[case]
        asked = _sides(origin_store, workspace, incoming)
    else:
        workspace, checkpoints = _six_checkpoints(history)
        asked = [checkpoints[0], checkpoints[3]]
    questions = _questions(asked, checkpoints, _members(origin_store, checkpoints, workspace))

    unheld: list[str] = []
    real_read, real_selected = history_module._History._read, history_module._History.selected

    def read(self: Any, checkpoint_id: str) -> Any:
        if checkpoint_id not in self._reads:
            unheld.append(checkpoint_id)
        return real_read(self, checkpoint_id)

    def selected(self: Any, checkpoint_id: str) -> Any:
        if checkpoint_id not in self._reads:
            unheld.append(checkpoint_id)
        return real_selected(self, checkpoint_id)

    monkeypatch.setattr(history_module._History, "_read", read)
    monkeypatch.setattr(history_module._History, "selected", selected)
    answers = history_module.held_identities_for(origin_store, workspace, asked)
    readings = {id(answer._history) for answer in answers.values()}
    assert len(asked) > 1 and len(readings) == 1
    reading = answers[asked[0]]._history
    assert unheld == []

    shared = list(answers.values())
    for question in questions:
        _ask(shared, question)
        assert reading.missing == set(), question
    views = [view for answer in shared for view in answer._before.values()]
    assert len(views) == len(asked) * len(checkpoints)
    assert all(view._history.missing == set() for view in views)
    assert unheld == []


def test_a_manifest_no_walk_opens_that_cannot_be_read_leaves_each_answer_its_own_reading(
    origin_store: OriginStore, history: History
) -> None:
    """T is the source of a `units` entry of X listing a Goal the draft does
    not cover X for, so no walk opens it. Where T reads, the step's answers
    share one reading; where it is moved away, each answer is over a reading
    of its own, and every question answers as each answer does alone."""
    t = history.checkpoint({"target-h": "H"})
    x = history.checkpoint({"target-h": "H"}, provenance=[carried(t, [decided(GOAL_H)])])
    a1 = history.checkpoint({"target-g": "G"})
    a2 = history.checkpoint({"target-g": "G2"}, provenance=[full(a1)])
    workspace = draft(a1, pending(x, "units", units=[decided(GOAL_G)], consideration_seq=1))
    checkpoints = [t, x, a1, a2]
    members = _members(origin_store, checkpoints, workspace)

    whole = history_module.held_identities_for(origin_store, workspace, [a2, a1])
    assert whole[a2]._history is whole[a1]._history
    with _moved_away(origin_store, t):
        apart = history_module.held_identities_for(origin_store, workspace, [a2, a1])
        assert apart[a2]._history is not apart[a1]._history
        outcomes = _ask_every_way(origin_store, workspace, [a2, a1], checkpoints, members)
        assert all(outcome[0] == "answered" for outcome in outcomes)


@pytest.mark.parametrize("spoiled", ["unparsable", "another-format-version", "another-origin"])
def test_a_manifest_no_walk_opens_that_reads_as_no_manifest_leaves_each_answer_its_own_reading(
    origin_store: OriginStore, history: History, spoiled: str
) -> None:
    """The history of the test above, T's manifest bytes that do not parse, a
    manifest of another format version under its own hash, or one naming
    another origin under its own hash, the module's kept reads emptied once
    it is written: whatever the reason T does not read, each answer of the
    step is over a reading of its own, and every question answers as each
    answer does alone."""
    if spoiled == "unparsable":
        t = history.checkpoint({"target-h": "H"})
        origin_store.checkpoint_path(t).write_bytes(b"{")
    elif spoiled == "another-format-version":
        payload = json.loads(manifest_bytes(history.manifest({"target-h": "H"})))
        payload["format_version"] = SHARING_FORMAT_VERSION + 1
        t = checkpoint_lab.put(origin_store, raw=canonical_json(payload))
    else:
        manifest = replace(history.manifest({"target-h": "H"}), origin="origin-aaaaaaaaaaaaaaaa")
        t = checkpoint_lab.put(origin_store, manifest, database=_DATABASE)
    history_module._READS.clear()
    x = history.checkpoint({"target-h": "H"}, provenance=[carried(t, [decided(GOAL_H)])])
    a1 = history.checkpoint({"target-g": "G"})
    a2 = history.checkpoint({"target-g": "G2"}, provenance=[full(a1)])
    workspace = draft(a1, pending(x, "units", units=[decided(GOAL_G)], consideration_seq=1))
    checkpoints = [x, a1, a2]
    members = _members(origin_store, checkpoints, workspace)

    apart = history_module.held_identities_for(origin_store, workspace, [a2, a1])
    assert apart[a2]._history is not apart[a1]._history
    outcomes = _ask_every_way(origin_store, workspace, [a2, a1], checkpoints, members)
    assert all(outcome[0] == "answered" for outcome in outcomes)


def test_a_step_over_an_origin_whose_identity_cannot_be_read_raises_at_its_first_answer(
    origin_store: OriginStore, example: DesignExample
) -> None:
    """With the origin's identity file gone, a step raises what
    `held_identities` raises for its first checkpoint, and a step of no
    checkpoint raises nothing."""
    origin_file = origin_store.root / "openphysics-origin.json"
    away = origin_file.with_name("openphysics-origin.json.away")
    workspace = draft(example.M)
    origin_file.rename(away)
    try:
        alone = _outcome(lambda: held_identities(origin_store, workspace, example.Q2))
        step = _outcome(lambda: history_module.held_identities_for(origin_store, workspace, [example.Q2, example.Q]))
        assert alone[0] == "raised" and step == alone
        assert history_module.held_identities_for(origin_store, workspace, []) == {}
    finally:
        away.rename(origin_file)


def test_a_draft_with_no_base_shares_one_reading(
    origin_store: OriginStore, example: DesignExample
) -> None:
    """A draft with no base and one pending row: the step's answers are over
    one reading."""
    workspace = draft(None, pending(example.Q, units=[decided(GOAL_G)], consideration_seq=1))
    answers = history_module.held_identities_for(origin_store, workspace, [example.Q2, example.Q])
    assert answers[example.Q2]._history is answers[example.Q]._history


def test_a_manifest_behind_the_base_no_walk_opens_that_cannot_be_read_leaves_each_answer_its_own_reading(
    origin_store: OriginStore, history: History
) -> None:
    """The base B names T in a considered `units` entry listing a user note,
    a family B's adopted scope leaves out, so no walk opens T. Where T reads,
    the step's answers share one reading; where it is moved away, each answer
    is over a reading of its own, and every question answers as each answer
    does alone."""
    note = file_unit("user_note_file", "user-notes/n.md")
    t = history.checkpoint({"target-h": "H"}, scope=("user_notes",))
    a1 = history.checkpoint({"target-g": "G"})
    a2 = history.checkpoint({"target-g": "G2"}, provenance=[full(a1)])
    b = history.checkpoint(
        {"target-g": "G"},
        provenance=[full(a1), replace(carried(t, [decided(note)], scope=("user_notes",)), order=1)],
        scope=("user_notes",),
    )
    workspace = draft(b)
    checkpoints = [t, a1, a2, b]
    members = _members(origin_store, checkpoints, workspace)

    whole = history_module.held_identities_for(origin_store, workspace, [a2, a1])
    assert whole[a2]._history is whole[a1]._history
    with _moved_away(origin_store, t):
        apart = history_module.held_identities_for(origin_store, workspace, [a2, a1])
        assert apart[a2]._history is not apart[a1]._history
        outcomes = _ask_every_way(origin_store, workspace, [a2, a1], checkpoints, members)
        assert all(outcome[0] == "answered" for outcome in outcomes)


def test_a_view_reads_over_a_history_of_its_own(
    origin_store: OriginStore, example: DesignExample
) -> None:
    """A `before_consideration` view of an answer of a step has its own
    `_History`, which keeps the answer's reading as its parent, and its own
    kept walks, and composes over its reading's continuations, not the
    answer's."""
    answers = history_module.held_identities_for(origin_store, draft(example.M), [example.Q2, example.Q])
    for answer in answers.values():
        view = answer.before_consideration(example.Q)
        assert view._history is not answer._history
        assert view._history._parent is answer._history
        assert view._history._walks is not answer._history._walks
        assert view._continuations is view._history._continuations
        assert view._continuations is not answer._continuations


def test_a_view_whose_cut_base_is_asked_for_by_selected_answers_over_the_cut_base(
    origin_store: OriginStore, history: History
) -> None:
    """B adopted P, then considered R and S in that order, and S is
    revisited. R's two ordered considerations, of Q (`x → x1`) and of Q2 (a
    removal of `x`), both reach Q's `x`, so an answer of the view asks
    `selected` for the base B after walking it cut. The view's reading keeps
    the cut base, so the view of the answer for X holds Q's `x` as `x` on the
    side and as R's `x1` in the workspace, with no route, under the base's own
    scope and under another, through `held_identities` and
    `held_identities_for`."""
    removal = IdentityEvent(kind="removal", member_family="node", source_ref="x", decision="kept_flagged")
    q = history.checkpoint({})
    p = history.checkpoint({}, provenance=[full(q)])
    q2 = history.checkpoint({}, provenance=[full(q)])
    s = history.checkpoint(
        {}, provenance=[replace(full(q, units=[decided(GOAL_G, "retained", substitution("x", "s"))]), order=1)]
    )
    r = history.checkpoint(
        {},
        provenance=[
            replace(full(q, units=[decided(GOAL_G, "retained", substitution("x", "x1"))]), order=1),
            replace(full(q2, units=[decided(GOAL_G, "retained", removal)]), order=2),
        ],
    )
    b = history.checkpoint(
        {},
        provenance=[
            full(p),
            replace(full(r, units=[decided(GOAL_G)]), order=1),
            replace(full(s, units=[decided(GOAL_G)]), order=2),
        ],
    )
    x = history.checkpoint({}, provenance=[full(q)])
    expected = Holding(side=frozenset({"x"}), workspace=frozenset({"x1"}), routes=None)
    for base_scope in ((), ("user_notes",)):
        workspace = draft(b, base_scope=base_scope)
        for answer in (
            held_identities(origin_store, workspace, x),
            history_module.held_identities_for(origin_store, workspace, [x, s])[x],
        ):
            view = answer.before_consideration(s)
            assert view.held(q, "node", "x", GOAL_G) == expected, base_scope
            assert dict(view.named) == {(q, "node", "x"): expected}, base_scope


#: The identity events a recorder's consideration of Q's `x` may carry.
_X_EVENTS: dict[str, tuple[IdentityEvent, ...]] = {
    "none": (),
    "x1": (substitution("x", "x1"),),
    "x2": (substitution("x", "x2"),),
    "kept": (IdentityEvent(kind="removal", member_family="node", source_ref="x", decision="kept_flagged"),),
    "deleted": (IdentityEvent(kind="removal", member_family="node", source_ref="x", decision="deleted"),),
}

#: A seeded sample of the shapes below: R's two events, the order in which
#: the base considers R, S and T, whether the first of them is the base's
#: adopted source too, and whether the base is adopted under its manifest's
#: own scope.
_SKELETONS = sorted(
    random.Random(1136).sample(
        list(
            itertools.product(
                _X_EVENTS, _X_EVENTS, ("".join(o) for o in itertools.permutations("RST")), (False, True), (True, False)
            )
        ),
        36,
    )
)


def _skeleton(history: History, first: str, second: str, order: str, merged: bool) -> dict[str, str]:
    """Q; P and Q2 each carry Q whole; R considers Q and then Q2, each with an
    event on `x` (`first`, `second`); S keeps Q's `x` as `s` and T Q2's as
    `t`; the base B considers R, S and T in ``order``, adopting P, or adopting
    the first of them in a merged entry; X carries Q whole."""
    def cp(*provenance: ProvenanceEntry) -> str:
        return history.checkpoint({}, provenance=provenance, with_database=False)

    def considered(source: str, place: int, *events: IdentityEvent) -> ProvenanceEntry:
        return replace(full(source, units=[decided(GOAL_G, "retained", *events)]), order=place)

    q = cp()
    p, q2 = cp(full(q)), cp(full(q))
    named = {
        "R": cp(considered(q, 1, *_X_EVENTS[first]), considered(q2, 2, *_X_EVENTS[second])),
        "S": cp(considered(q, 1, substitution("x", "s"))),
        "T": cp(considered(q2, 1, substitution("x", "t"))),
    }
    entries = [] if merged else [full(p)]
    for place, name in enumerate(order, start=1):
        entry = considered(named[name], place)
        if merged and place == 1:
            entry = replace(entry, adopted_scope=(), considered_scope=(), considered_kind="full")
        entries.append(entry)
    return {**named, "Q": q, "B": cp(*entries), "X": cp(full(q))}


def _holding_text(holding: Holding | None) -> str:
    """A holding as `side|workspace|routes`, each sorted, `*` for no routes."""
    if holding is None:
        return "-"
    routes = "*" if holding.routes is None else ",".join(sorted(f"{a}>{b}" for a, b in holding.routes))
    return "|".join((",".join(sorted(holding.side)), ",".join(sorted(holding.workspace)), routes))


def _skeleton_views(
    answers_for: Callable[[OriginDraft, Sequence[str]], Mapping[str, Any]], names: Mapping[str, str], own_scope: bool
) -> str:
    """With the base adopted under its manifest's own scope or another, for
    the answers of X, R, S and T, what each one's view of the revisited R, S
    and T holds of Q's `x`."""
    base_scope = () if own_scope else ("user_notes",)
    answers = answers_for(draft(names["B"], base_scope=base_scope), [names[n] for n in "XRST"])
    texts = []
    for name in "XRST":
        for revisited in "RST":
            view = answers[names[name]].before_consideration(names[revisited])
            texts.append(_holding_text(view.held(names["Q"], "node", "x", GOAL_G)))
    return " ".join(texts)


#: What each sampled shape's views hold, as `_skeleton_views` writes it: the
#: answers of a view whose reading keeps its cut reads for its life, a read
#: `selected` makes of a cut recorder among them, with the walks and
#: continuations its answers make kept over them.
_SKELETON_VIEWS: dict[tuple[str, str, str, bool, bool], str] = {
    ('deleted', 'kept', 'STR', False, True): 'x|x|x>x x|x|* x|x|x>x x|x|x>x x|x|* x|x|x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('deleted', 'kept', 'TRS', False, True): 'x|t,x|* x|x|* x|x|* x|t,x|* x|x|* x|x|* s|t,x|* s|x|* s|x|* t|t,x|* t|x|* t|x|*',
    ('deleted', 'x1', 'RTS', True, False): 'x|x|* x|x|* x|x|* x|x|* x|x|* x|x|* s|x|* s|x|* s|x|* t|x|* t|x|* t|x|*',
    ('deleted', 'x1', 'SRT', True, False): 'x|s|* x|s|* x|s|* x|s|* x|s|* x|s|* s|s|* s|s|* s|s|* t|s|* t|s|* t|s|*',
    ('deleted', 'x1', 'STR', False, True): 'x|x|x>x x|x|* x|x|x>x x|x|x>x x|x|* x|x|x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('deleted', 'x2', 'RST', True, False): 'x|x|* x|x|* x|x|x>x x|x|* x|x|* x|x|x>x s|x|* s|x|* s|s|* t|x|* t|x|* t|s|*',
    ('deleted', 'x2', 'TRS', False, True): 'x|t,x|* x|x|* x|x|* x|t,x|* x|x|* x|x|* s|t,x|* s|x|* s|x|* t|t,x|* t|x|* t|x|*',
    ('kept', 'none', 'TSR', True, True): 'x|s|* x|t|* x|t|* x|s|* x|t|* x|t|* s|s|* s|t|* s|t|* t|s|* t|t|* t|t|*',
    ('kept', 'x2', 'RTS', False, True): 'x|x|* x|x|* x|x|* x|x|* x|x|* x|x|* s|x|* s|x|* s|x|* t|x|* t|x|* t|x|*',
    ('kept', 'x2', 'SRT', False, True): 'x|x|x>x x|x|* x|x|x>x x|x|x>x x|x|* x|x|x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('none', 'deleted', 'STR', False, False): 'x|x|x>x x|x|* x|x|x>x x|x|x>x x|x|* x|x|x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('none', 'deleted', 'STR', True, True): 'x|s|* x|s|* x|s|* x|s|* x|s|* x|s|* s|s|* s|s|* s|s|* t|s|* t|s|* t|s|*',
    ('none', 'deleted', 'TRS', True, False): 'x|t|* x|x|* x|t|* x|t|* x|x|* x|t|* s|t|* s|x|* s|t|* t|t|* t|x|* t|t|*',
    ('none', 'deleted', 'TSR', True, False): 'x|s|* x|t|* x|t|* x|s|* x|t|* x|t|* s|s|* s|t|* s|t|* t|s|* t|t|* t|t|*',
    ('none', 'none', 'TRS', True, False): 'x|t|* x|x|* x|t|* x|t|* x|x|* x|t|* s|t|* s|x|* s|t|* t|t|* t|x|* t|t|*',
    ('none', 'x1', 'SRT', False, False): 'x|x|x>x x|x|* x|x|x>x x,x1|s,x|x1>s,x>x x,x1|x|* x,x1|s,x|x1>s,x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('none', 'x1', 'SRT', True, True): 'x|s|* x|s|* x|s|* x,x1|s|* x,x1|s|* x,x1|s|* s|s|* s|s|* s|s|* t|s|* t|s|* t|s|*',
    ('none', 'x1', 'TSR', True, True): 'x|s|* x|t|* x|t|* x,x1|s|* x,x1|t|* x,x1|t|* s|s|* s|t|* s|t|* t|s|* t|t|* t|t|*',
    ('none', 'x2', 'TRS', True, False): 'x|t|* x|x|* x|t|* x,x2|t|* x,x2|x|* x,x2|t|* s|t|* s|x|* s|t|* t|t|* t|x|* t|t|*',
    ('x1', 'deleted', 'TRS', True, True): 'x|t|* x|x1|* x|t|* x|t|* x|x1|* x|t|* s|t|* s|x1|* s|t|* t|t|* t|x1|* t|t|*',
    ('x1', 'kept', 'RST', False, False): 'x|x|* x|x1|* x|x|x>x x|x|* x|x1|* x|x|x>x s|x|* s|x1|* s|s,x1|* t|x|* t|x1|* t|s|*',
    ('x1', 'none', 'RTS', False, True): 'x|x|* x|x|x>x x|x|x>x x,x1|x|* x,x1|x,x1|x1>x1,x>x x,x1|x,x1|x1>x1,x>x s|x|* s|x1|* s|x1|* t|x|* t|x1|* t|x1|*',
    ('x1', 'x2', 'RST', False, False): 'x|x|* x|x|x>x x|x|x>x x2|x|* x2|x2|* x2|s,x2|* s|x|* s|x1|* s|s,x1|* t|x|* t|x2|* t|s,x2|*',
    ('x2', 'deleted', 'RST', False, True): 'x|x|* x|x2|* x|x|x>x x|x|* x|x2|* x|x|x>x s|x|* s|x2|* s|s,x2|* t|x|* t|x2|* t|s|*',
    ('x2', 'deleted', 'RST', True, True): 'x|x2|* x|x2|* x|s,x2|* x|x2|* x|x2|* x|s|* s|x2|* s|x2|* s|s,x2|* t|x2|* t|x2|* t|s|*',
    ('x2', 'deleted', 'TRS', False, False): 'x|t,x|* x|x2|* x|x|* x|t,x|* x|x2|* x|x|* s|t,x|* s|x2|* s|x|* t|t,x|* t|x2|* t|x|*',
    ('x2', 'deleted', 'TRS', True, True): 'x|t|* x|x2|* x|t|* x|t|* x|x2|* x|t|* s|t|* s|x2|* s|t|* t|t|* t|x2|* t|t|*',
    ('x2', 'kept', 'RST', False, True): 'x|x|* x|x2|* x|x|x>x x|x|* x|x2|* x|x|x>x s|x|* s|x2|* s|s,x2|* t|x|* t|x2|* t|s|*',
    ('x2', 'kept', 'SRT', True, True): 'x|s|* x|s|* x|s,x2|* x|s|* x|s|* x|s|* s|s|* s|s|* s|s,x2|* t|s|* t|s|* t|s|*',
    ('x2', 'kept', 'STR', False, True): 'x|x|x>x x|x|* x|x|x>x x|x|x>x x|x|* x|x|x>x s|s|* s|x|* s|s|* t|s|* t|x|* t|s|*',
    ('x2', 'kept', 'TRS', False, True): 'x|t,x|* x|x2|* x|x|* x|t,x|* x|x2|* x|x|* s|t,x|* s|x2|* s|x|* t|t,x|* t|x2|* t|x|*',
    ('x2', 'kept', 'TSR', True, False): 'x|s|* x|t|* x|t|* x|s|* x|t|* x|t|* s|s|* s|t|* s|t|* t|s|* t|t|* t|t|*',
    ('x2', 'x1', 'RTS', False, False): 'x|x|* x|x|x>x x|x|x>x x1|x|* x1|x1|* x1|x1|* s|x|* s|x2|* s|x2|* t|x|* t|x1|* t|x1|*',
    ('x2', 'x1', 'TSR', True, False): 'x|s|* x|t|* x|t|* x1|s|* x1|t|* x1|t|* s|s|* s|t|* s|t|* t|s|* t|t|* t|t|*',
    ('x2', 'x2', 'RTS', False, False): 'x|x|* x|x|x>x x|x|x>x x2|x|* x2|x2|* x2|x2|* s|x|* s|x2|* s|x2|* t|x|* t|x2|* t|x2|*',
    ('x2', 'x2', 'SRT', True, False): 'x|s|* x|s|* x|s,x2|* x2|s|* x2|s|* x2|s,x2|* s|s|* s|s|* s|s,x2|* t|s|* t|s|* t|s,x2|*',
}


def test_each_view_of_a_sample_of_ordered_considerations_holds_what_its_cut_reading_holds(
    origin_store: OriginStore, history: History
) -> None:
    """Over the sampled shapes of `_skeleton`, every view of a revisited
    consideration, of the answers of one step, holds Q's `x` as it is
    written out: as the view's reading holds the base cut, whatever an answer
    over it asks `selected` for."""
    def step(workspace: OriginDraft, asked: Sequence[str]) -> Mapping[str, Any]:
        return history_module.held_identities_for(origin_store, workspace, asked)

    assert len(_SKELETON_VIEWS) == len(_SKELETONS)
    for shape in _SKELETONS:
        names = _skeleton(history, *shape[:4])
        assert _skeleton_views(step, names, shape[4]) == _SKELETON_VIEWS[shape], shape


def test_selected_of_a_cut_recorder_leaves_a_views_reading_holding_the_cut_read(
    origin_store: OriginStore, history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The history of the cut-base test. The view of the answer for X holds the
    base B cut at S's consideration; `selected` of B answers the very cut read
    and leaves the view's reading holding it, and so do the answer's own
    questions, which ask `selected` for B. The view answers as one over a
    reading `selected` never touched: `selected` answering from what a reading
    holds."""
    removal = IdentityEvent(kind="removal", member_family="node", source_ref="x", decision="kept_flagged")
    q = history.checkpoint({})
    p = history.checkpoint({}, provenance=[full(q)])
    q2 = history.checkpoint({}, provenance=[full(q)])
    s = history.checkpoint(
        {}, provenance=[replace(full(q, units=[decided(GOAL_G, "retained", substitution("x", "s"))]), order=1)]
    )
    r = history.checkpoint(
        {},
        provenance=[
            replace(full(q, units=[decided(GOAL_G, "retained", substitution("x", "x1"))]), order=1),
            replace(full(q2, units=[decided(GOAL_G, "retained", removal)]), order=2),
        ],
    )
    b = history.checkpoint(
        {},
        provenance=[
            full(p),
            replace(full(r, units=[decided(GOAL_G)]), order=1),
            replace(full(s, units=[decided(GOAL_G)]), order=2),
        ],
    )
    x = history.checkpoint({}, provenance=[full(q)])
    workspace = draft(b)

    view = held_identities(origin_store, workspace, x).before_consideration(s)
    cut = view._history._reads[b]
    assert cut is not None and {entry.source for entry in cut.provenance} == {p, r}
    assert view._history.selected(b) is cut
    assert view._history._reads[b] is cut
    held = view.held(q, "node", "x", GOAL_G)
    named = dict(view.named)
    assert view._history._reads[b] is cut

    real = history_module._History.selected

    def untouched(self: Any, checkpoint_id: str) -> Any:
        held_read = self._reads.get(checkpoint_id)
        return held_read if held_read is not None else real(self, checkpoint_id)

    monkeypatch.setattr(history_module._History, "selected", untouched)
    other = held_identities(origin_store, workspace, x).before_consideration(s)
    assert other.held(q, "node", "x", GOAL_G) == held
    assert dict(other.named) == named


def test_a_view_of_a_view_answers_alike_whatever_its_parent_view_was_asked_first(
    origin_store: OriginStore, history: History
) -> None:
    """A shape of `_skeleton` the pinned table does not hold: R considers Q
    with `x → x1` and Q2 with `x` kept against its removal, and the base
    considers R, T and S in that order, adopted under its manifest's own
    scope. R's answer, its view of T, and that view's view of S: the child's
    `named` and its holding of Q's `x` are alike whether the parent view was
    asked `named` and every `held` first or not, through `held_identities` and
    `held_identities_for`."""
    assert ("x1", "kept", "RTS", False, True) not in _SKELETON_VIEWS
    names = _skeleton(history, "x1", "kept", "RTS", False)
    workspace = draft(names["B"], base_scope=())
    members = _members(origin_store, [names[n] for n in "QRSTBX"], workspace)

    def answer_for_r(how: str) -> Any:
        if how == "alone":
            return held_identities(origin_store, workspace, names["R"])
        return history_module.held_identities_for(origin_store, workspace, [names[n] for n in "XRST"])[names["R"]]

    for how in ("alone", "step"):
        children = []
        for ask_first in (True, False):
            parent = answer_for_r(how).before_consideration(names["T"])
            if ask_first:
                dict(parent.named)
                for member in members:
                    parent.held(*member)
            child = parent.before_consideration(names["S"])
            children.append((dict(child.named), child.held(names["Q"], "node", "x", GOAL_G)))
        assert children[0] == children[1], how


def test_each_function_composing_over_a_history_refuses_a_manifest_its_composition_reads(
    origin_store: OriginStore, history: History
) -> None:
    """The history of the history-cost stage's plan review, without its
    checkpoint nothing names: seven checkpoints, C1, C2, C3, C5, C6, C7 and C9,
    and a draft based on C7. C3's manifest moved away, no coverage walk
    reaches C3, and the continuations
    `_records` composes read it: `recorded_dispositions`,
    `lineage_substitutions` and `held_identities` of C9 and of C7, and
    `held_identities_for` of both, refuse, naming C3. With the manifest back
    each answers."""

    def renamed(source: int, target: int, disposition: str = "retained") -> UnitDisposition:
        return decided(_file(source), disposition, _renamed(source, target))

    def units(source: str, *dispositions: UnitDisposition, order: int) -> ProvenanceEntry:
        return replace(carried(source, dispositions), order=order)

    c1, c3 = history.checkpoint({}), history.checkpoint({})
    c2 = history.checkpoint({}, provenance=[units(c1, renamed(1, 0), order=1)])
    c5 = history.checkpoint({}, provenance=[full(c2)])
    c6 = history.checkpoint(
        {}, provenance=[units(c3, renamed(2, 1, "rejected"), order=1), units(c5, decided(_file(1)), order=2)]
    )
    c7 = history.checkpoint({}, provenance=[units(c1, order=1), units(c6, renamed(1, 0), order=2)])
    c9 = history.checkpoint({}, provenance=[full(c7)])
    workspace = draft(c7)
    assert _sides(origin_store, workspace, c9) == [c9, c7]
    asks: list[Callable[[], Any]] = [
        ask
        for checkpoint in (c9, c7)
        for ask in (
            lambda checkpoint=checkpoint: recorded_dispositions(origin_store, workspace, checkpoint),
            lambda checkpoint=checkpoint: lineage_substitutions(origin_store, workspace, checkpoint),
            lambda checkpoint=checkpoint: held_identities(origin_store, workspace, checkpoint),
        )
    ] + [lambda: history_module.held_identities_for(origin_store, workspace, [c9, c7])]
    with _moved_away(origin_store, c3):
        for ask in asks:
            with pytest.raises(CheckpointIncompleteError, match=c3[:12]):
                ask()
    for ask in asks:
        ask()


def _five_checkpoints(history: History) -> tuple[OriginDraft, list[str]]:
    """C0 to C4, and a draft based on C4: C4 considers C0 and C3 in `units`
    entries, C3 considers C0, C1 and C2, and the identity events of their
    entries rename files of C0 and C1 into one another. The draft and the five
    checkpoints in order."""

    def units(source: str, order: int, dispositions: Sequence[UnitDisposition]) -> ProvenanceEntry:
        return replace(carried(source, dispositions), order=order)

    def whole(source: str, order: int, dispositions: Sequence[UnitDisposition]) -> ProvenanceEntry:
        return replace(full(source, units=dispositions), order=order)

    c0, c1, c2 = (history.checkpoint({}) for _ in range(3))
    c3 = history.checkpoint(
        {},
        provenance=[
            units(c0, 1, [decided(_file(0), "retained", _renamed(1, 2)), decided(_file(1), "retained")]),
            units(c1, 2, [decided(_file(1), "retained", _renamed(2, 0)), decided(_file(2), "retained")]),
            whole(c2, 3, [decided(_file(0), "rejected"), decided(_file(1), "retained")]),
        ],
    )
    c4 = history.checkpoint(
        {},
        provenance=[
            units(c0, 2, [decided(_file(1), "retained", _renamed(2, 2)), decided(_file(2), "retained", _renamed(0, 1))]),
            units(c3, 1, [decided(GOAL_G, "retained", substitution("y", "x2")), decided(_file(0), "retained", _renamed(1, 3))]),
        ],
    )
    return draft(c4), [c0, c1, c2, c3, c4]


def test_a_question_that_reads_a_manifest_that_has_not_arrived_refuses_and_so_does_its_answer_after(
    origin_store: OriginStore, history: History
) -> None:
    """The five checkpoints, C1's manifest moved away. The answer for C2
    builds; a `held` of C2's `y` reads C1 and refuses, naming it; asked again
    it refuses, and so does `named`. With C1's manifest back the same answer
    still refuses, its reading keeping the miss, and a new answer answers;
    through `held_identities` and `held_identities_for`."""
    workspace, (_, c1, c2, _, _) = _five_checkpoints(history)
    builds: list[Callable[[], Any]] = [
        lambda: held_identities(origin_store, workspace, c2),
        lambda: history_module.held_identities_for(origin_store, workspace, [c2])[c2],
    ]
    for build in builds:
        with _moved_away(origin_store, c1):
            answer = build()
            for _ in range(2):
                with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                    answer.held(c2, "node", "y", GOAL_G)
            with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                answer.named
        with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
            answer.held(c2, "node", "y", GOAL_G)
        with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
            answer.named
        fresh = build()
        fresh.held(c2, "node", "y", GOAL_G)
        dict(fresh.named)


def test_a_view_refuses_once_the_answer_it_was_taken_from_has_refused(
    origin_store: OriginStore, history: History
) -> None:
    """The five checkpoints, C1's manifest moved away. For each of C0 to C3, a
    view of the answer for C2 taken before the answer's first refusing
    question answers `named` and `held` over a reading of its own that has met
    nothing missing; once the answer has refused, the view refuses `named` and
    `held`, and `before_consideration` refuses, of that checkpoint and of
    another."""
    workspace, checkpoints = _five_checkpoints(history)
    c1, c2, c4 = checkpoints[1], checkpoints[2], checkpoints[4]
    with _moved_away(origin_store, c1):
        for source in checkpoints[:4]:
            answer = held_identities(origin_store, workspace, c2)
            view = answer.before_consideration(source)
            dict(view.named)
            view.held(c2, "node", "y", GOAL_G)
            assert view._history.missing == set(), source
            with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                answer.held(c2, "node", "y", GOAL_G)
            with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                view.named
            with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                view.held(c2, "node", "y", GOAL_G)
            for again in (source, c4):
                with pytest.raises(CheckpointIncompleteError, match=c1[:12]):
                    answer.before_consideration(again)


def test_a_view_walks_each_of_its_seeds_once_over_its_own_reading(
    origin_store: OriginStore, history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shape of `_skeleton` whose base considers R, with its two ordered
    considerations of Q's `x`, then T and S. The view of the answer for X that
    sets S's consideration aside, built and then asked `named` and every
    `held` twice, walks over its own reading, and walks no seeds twice under
    the same set-aside there."""
    names = _skeleton(history, "x1", "kept", "RTS", False)
    workspace = draft(names["B"])
    members = _members(origin_store, [names[n] for n in "QRSTBX"], workspace)
    answer = held_identities(origin_store, workspace, names["X"])
    walks: list[tuple[Any, Any]] = []
    real = history_module._propagate_walk

    def walk(reading: Any, seeds: Any, *, set_aside: frozenset[str] = frozenset()) -> Any:
        walks.append((reading, (tuple(seeds.items()), set_aside)))
        return real(reading, seeds, set_aside=set_aside)

    monkeypatch.setattr(history_module, "_propagate_walk", walk)
    view = answer.before_consideration(names["S"])
    for _ in range(2):
        dict(view.named)
        for member in members:
            view.held(*member)
    keys = [key for reading, key in walks if reading is view._history]
    assert keys, "the view walked nothing over its own reading"
    assert len(keys) == len(set(keys)), f"{len(keys) - len(set(keys))} walks repeat one"


def test_a_view_follows_a_member_through_its_own_cut_reading_alone(
    origin_store: OriginStore, history: History
) -> None:
    """C1 carries C0's `f3`; C2 considers C0 whole and renames `f3` to `f2`;
    C3 considers C1 and renames `f3` to `f1`; C4, the draft's base, considers
    C2's `f3` (renamed to `f1`) first and C3's `f1` (renamed to `f0`) second.
    The view of the answer for C4 that reopens C1 cuts C3 before its
    consideration of C1, so no continuation of the view leads from C3's `f1`
    back to C0's `f3`: the view holds C0's `f3` as `f2`, through C2 alone. A
    view composing over the continuations of the answer's reading, which holds
    C3 whole, holds it as C4's `f0`."""

    def moved(source: int, target: int) -> UnitDisposition:
        return decided(_file(source), "retained", _renamed(source, target))

    c0 = history.checkpoint({})
    c1 = history.checkpoint({}, provenance=[replace(carried(c0, [decided(_file(3))]), order=1)])
    c2 = history.checkpoint({}, provenance=[replace(full(c0, units=[moved(3, 2)]), order=1)])
    c3 = history.checkpoint({}, provenance=[replace(carried(c1, [moved(3, 1)]), order=1)])
    c4 = history.checkpoint(
        {}, provenance=[replace(carried(c2, [moved(3, 1)]), order=1), replace(carried(c3, [moved(1, 0)]), order=2)]
    )
    f2 = _file(2).unit_id
    expected = Holding(side=frozenset({f2}), workspace=frozenset({f2}))
    for answer in (
        held_identities(origin_store, draft(c4), c4),
        history_module.held_identities_for(origin_store, draft(c4), [c4, c1])[c4],
    ):
        view = answer.before_consideration(c1)
        assert view.held(c0, "research_file", _file(3).unit_id, _file(3)) == expected
        assert view.named[(c0, "research_file", _file(3).unit_id)] == expected


def _cut_provenance(provenance: Sequence[ProvenanceEntry], own_order: int) -> tuple[ProvenanceEntry, ...]:
    """§ `history.py`'s cut of one publication at a consideration's order:
    the entries before it stay, the adopted one among them, and an entry at or
    after it keeps a merged entry's adopted coverage alone."""
    kept: list[ProvenanceEntry] = []
    for entry in provenance:
        if entry.order == 0 or entry.order < own_order:
            kept.append(entry)
        elif entry.adopted_scope is not None:
            kept.append(ProvenanceEntry(source=entry.source, kind="full", scope=entry.adopted_scope))
    return tuple(kept)


def _statically_cut_view(
    origin: OriginStore,
    workspace: OriginDraft,
    checkpoint: str,
    source: str,
    checkpoints: Sequence[str],
    members: Sequence[tuple[str, str, str, UnitRef]],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[Any, Holding], list[Holding | None]]:
    """What the view of the answer for ``checkpoint`` that reopens ``source``
    holds, derived without the view: every publication of ``checkpoints`` that
    considers ``source`` is read cut at that consideration's order, the draft
    keeps the pending rows considered before ``source``'s, a pending
    ``source`` other than the base is set aside, and an ordinary answer is
    built over those reads and asked `named` and each `held`."""
    real = history_module._read_manifest
    origin_id = origin.identity().origin_id
    cut: dict[str, int] = {}
    for recorder in checkpoints:
        own = next((entry for entry in real(origin, recorder, origin_id).provenance
                    if entry.source == source and entry.order), None)
        if own is not None:
            cut[recorder] = own.order
    row = next((row for row in workspace.pending_sources if row.source_checkpoint == source), None)
    earlier = tuple(
        other for other in workspace.pending_sources
        if row is not None and other.consideration_seq < row.consideration_seq
    )
    set_aside = frozenset({source}) if row is not None and source != workspace.base_checkpoint else frozenset()

    def read(origin_: OriginStore, checkpoint_id: str, origin_id_: str) -> Any:
        manifest = real(origin_, checkpoint_id, origin_id_)
        if checkpoint_id not in cut:
            return manifest
        return replace(manifest, provenance=_cut_provenance(manifest.provenance, cut[checkpoint_id]))

    with monkeypatch.context() as patch:
        patch.setattr(history_module, "_read_manifest", read)
        answer = history_module._HeldIdentities(
            history_module._History(origin), replace(workspace, pending_sources=earlier), checkpoint,
            set_aside=set_aside,
        )
        return dict(answer.named), [answer.held(*member) for member in members]


def test_each_view_of_the_sampled_skeletons_holds_what_an_answer_over_statically_cut_reads_holds(
    origin_store: OriginStore, history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the 36 sampled shapes of `_skeleton`, for the answers of X, R, S,
    T and the base B, through `held_identities_for`: each view of the
    revisited R, S and T answers `named` and every `held` of the history's
    members as an ordinary answer does over the publications that consider
    the revisited checkpoint read cut as § `history.py` words it
    (`_statically_cut_view`)."""
    compared = 0
    for shape in _SKELETONS:
        names = _skeleton(history, *shape[:4])
        workspace = draft(names["B"], base_scope=() if shape[4] else ("user_notes",))
        checkpoints = [names[n] for n in "QRSTBX"]
        members = _members(origin_store, checkpoints, workspace)
        asked = [names[n] for n in "XRSTB"]
        answers = history_module.held_identities_for(origin_store, workspace, asked)
        for checkpoint in asked:
            for revisited in "RST":
                view = answers[checkpoint].before_consideration(names[revisited])
                derived = _statically_cut_view(
                    origin_store, workspace, checkpoint, names[revisited], checkpoints, members, monkeypatch
                )
                assert (dict(view.named), [view.held(*member) for member in members]) == derived, (shape, revisited)
                compared += 1
    assert compared == 36 * 5 * 3


def test_a_step_of_no_checkpoint_reads_nothing_and_one_named_twice_is_answered_once(
    origin_store: OriginStore, example: DesignExample, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_identity, real_open = OriginStore.identity, OriginStore.read_checkpoint

    def identity(self: OriginStore) -> Any:
        calls.append("identity")
        return real_identity(self)

    def read_checkpoint(self: OriginStore, checkpoint_id: str) -> Any:
        calls.append(checkpoint_id)
        return real_open(self, checkpoint_id)

    monkeypatch.setattr(OriginStore, "identity", identity)
    monkeypatch.setattr(OriginStore, "read_checkpoint", read_checkpoint)
    assert history_module.held_identities_for(origin_store, draft(example.M), []) == {}
    assert calls == []

    built: list[str] = []
    real_init = history_module._HeldIdentities.__init__

    def init(self: Any, history: Any, draft: OriginDraft, checkpoint: str, **kwargs: Any) -> None:
        built.append(checkpoint)
        real_init(self, history, draft, checkpoint, **kwargs)

    monkeypatch.setattr(history_module._HeldIdentities, "__init__", init)
    answers = history_module.held_identities_for(
        origin_store, draft(example.M), [example.Q2, example.Q, example.Q2]
    )
    assert list(answers) == [example.Q2, example.Q] and built == [example.Q2, example.Q]
