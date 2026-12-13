"""Authored edges, local decisions and particular incoming identity paths."""
from dataclasses import replace

import pytest

from openphysics.sharing.history import held_identities, is_covered, recorded_dispositions, _Continuations, _History
from openphysics.sharing.origin import OriginStore, manifest_bytes, manifest_from_json, manifest_to_json
from openphysics.errors import ValidationError
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.types import FileAnchor, IdentityEvent, UnitRef
from test_history import History, GOAL_G, decided, draft, full, pending, substitution


def _group(tmp_path, reverse=False, independent=False):
    origin = OriginStore.create(tmp_path / "origin", label="ordered", audience="personal")
    h = History(origin)
    s = h.checkpoint({"node-a": "original"})
    x = h.checkpoint({"node-b": "first"}, provenance=[full(s, units=[
        decided(GOAL_G, "retained", substitution("node-a", "node-b")),
    ])])
    x2 = h.checkpoint({"node-b": "second"}, provenance=[full(s if independent else x)])
    x3 = h.checkpoint({"node-b": "third"}, provenance=[full(x2)])
    first = decided(GOAL_G, "retained", substitution("node-b", "node-c"))
    second = decided(GOAL_G, "retained", substitution("node-b", "node-d"))
    orders = (2, 1) if reverse else (1, 2)
    rows = draft(s, pending(x, units=[first], consideration_seq=orders[0]),
                 pending(x2, units=[second], consideration_seq=orders[1]))
    z = h.checkpoint({"node-a": "original", "node-c": "first", "node-d": "second"}, provenance=[
        full(s), replace(full(x, units=[first]), order=orders[0]),
        replace(full(x2, units=[second]), order=orders[1]),
    ])
    return origin, h, s, x, x2, x3, z, rows


@pytest.mark.parametrize("reverse", [False, True])
def test_successive_decisions_keep_their_effect_and_raw_copy_attribution(tmp_path, reverse):
    origin, _, s, x, x2, x3, z, rows = _group(tmp_path, reverse)
    expected = "node-c" if reverse else "node-d"
    before = held_identities(origin, rows, x3)
    after = held_identities(origin, draft(z), x3)
    assert before.held(x, "node", "node-b", GOAL_G).workspace == {expected}
    assert after.held(x, "node", "node-b", GOAL_G).workspace == {expected}
    assert after.held(s, "node", "node-a", GOAL_G).workspace == (
        {"node-c", "node-d"} if reverse else {expected}
    )
    receiver = held_identities(origin, draft(x), z)
    assert receiver.held(x, "node", "node-b", GOAL_G).side == {expected}
    raw = _Continuations(_History(origin))
    assert ("node-b", GOAL_G) in raw.of(z, "node", "node-c", GOAL_G)[x]
    assert ("node-b", GOAL_G) in raw.of(z, "node", "node-d", GOAL_G)[x2]
    manifest = origin.read_checkpoint(z).manifest
    assert {(entry.source, event.local_ref) for entry in manifest.provenance
            for unit in entry.units for event in unit.events} == {(x, "node-c"), (x2, "node-d")}


def test_local_order_cannot_replace_an_independent_lineage(tmp_path):
    origin, _, s, x, x2, _, z, _ = _group(tmp_path, independent=True)
    held = held_identities(origin, draft(z), z)
    assert held.held(x, "node", "node-b", GOAL_G).side == {"node-c"}
    assert held.held(x2, "node", "node-b", GOAL_G).side == {"node-d"}


@pytest.mark.parametrize("published", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
def test_an_independent_original_path_does_not_follow_an_aligned_copy(tmp_path, published, mixed):
    origin, h, s, x, _, _, _, _ = _group(tmp_path)
    carl = h.checkpoint({"node-a": "Carl"}, provenance=[full(s)])
    incoming = h.checkpoint({"node-a": "Carl", "node-b": "X"}, provenance=[full(carl), full(x)]) if mixed else carl
    choice = decided(GOAL_G, "retained", substitution("node-b", "node-c"))
    rows = draft(s, pending(x, units=[choice], consideration_seq=1))
    if published:
        z = h.checkpoint({"node-a": "own", "node-c": "kept"}, provenance=[full(s), full(x, units=[choice])])
        rows = draft(z)
    answer = held_identities(origin, rows, incoming).held(s, "node", "node-a", GOAL_G)
    if mixed:
        assert answer.routes == {("node-a", "node-a"), ("node-b", "node-c")}
    else:
        assert answer.side == {"node-a"} and answer.workspace == {"node-a"}


@pytest.mark.parametrize("reverse", [False, True])
def test_revisit_keeps_each_published_prior_decision_cut(tmp_path, reverse):
    origin, _, s, x, x2, x3, z, rows = _group(tmp_path, reverse)
    before = held_identities(origin, rows, x3)
    after = held_identities(origin, draft(z), x3)
    for selected in (x, x2):
        for checkpoint, member in ((s, "node-a"), (x, "node-b"), (x2, "node-b")):
            old = before.before_consideration(selected).held(checkpoint, "node", member, GOAL_G)
            new = after.before_consideration(selected).held(checkpoint, "node", member, GOAL_G)
            if old is not None and new is not None:
                assert new.side == old.side and new.workspace == old.workspace


@pytest.mark.parametrize("defect", ["duplicate_order", "gapped_order", "base_disposition", "scope_union", "second_adopted",
                                   "two_merged", "missing_role", "ill_typed_kind", "negative", "boolean", "unit_outside_considered_scope"])
def test_invalid_publication_roles_are_refused(tmp_path, defect):
    origin, _, _, _, _, _, z, _ = _group(tmp_path)
    payload = manifest_to_json(origin.read_checkpoint(z).manifest)
    considered = [entry for entry in payload["provenance"] if entry["order"]]
    if defect == "duplicate_order":
        considered[1]["order"] = considered[0]["order"]
    elif defect == "gapped_order":
        next(entry for entry in considered if entry["order"] == 2)["order"] = 3
    elif defect == "base_disposition":
        considered[0]["order"] = 0
    elif defect == "scope_union":
        considered[0].update(adopted_scope=["presentation"], considered_scope=[], considered_kind="full")
    elif defect == "second_adopted":
        considered[0].update(adopted_scope=[], considered_scope=[], considered_kind="full")
    elif defect == "two_merged":
        for entry in considered:
            entry.update(adopted_scope=[], considered_scope=[], considered_kind="full")
        payload["provenance"] = considered
    elif defect == "missing_role":
        considered[0]["considered_scope"] = []
    elif defect == "ill_typed_kind":
        considered[0].update(order=1, adopted_scope=[], considered_scope=[], considered_kind=[])
        payload["provenance"] = considered[:1]
    elif defect in {"negative", "boolean"}:
        considered[0]["order"] = -1 if defect == "negative" else True
    else:
        considered[0].update(order=1, adopted_scope=["main_agent"], considered_scope=[], considered_kind="units", scope=["main_agent"])
        payload["provenance"] = considered[:1]
        considered[0]["units"][0].update(family="main_agent_file")
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


def test_encoding_also_refuses_a_gap_in_publication_order(tmp_path):
    origin, _, _, _, _, _, z, _ = _group(tmp_path)
    manifest = origin.read_checkpoint(z).manifest
    with pytest.raises(ValidationError, match="dense"):
        manifest_to_json(replace(manifest, provenance=tuple(
            replace(entry, order=3) if entry.order == 2 else entry for entry in manifest.provenance
        )))


def test_ordered_members_checks_carried_members_instead_of_unrelated_event_pairs(tmp_path, monkeypatch):
    origin = OriginStore.create(tmp_path / "origin", label="event-index", audience="personal")
    h = History(origin)
    left = [f"node-left-{index}" for index in range(48)]
    right = [f"node-right-{index}" for index in range(48)]
    s = h.checkpoint({member: "original" for member in [*left, *right, "node-shared"]})
    x = h.checkpoint({member: "next" for member in [*left, *right, "node-renamed"]}, provenance=[
        full(s, units=[decided(GOAL_G, "retained", substitution("node-shared", "node-renamed"))]),
    ])
    first = [substitution(member, f"{member}-copy") for member in [*left, "node-shared"]]
    second = [substitution(member, f"{member}-copy") for member in [*right, "node-renamed"]]
    z = h.checkpoint({event.local_ref: "copy" for event in [*first, *second]}, provenance=[
        replace(full(s, units=[decided(GOAL_G, "retained", *first)]), order=1),
        replace(full(x, units=[decided(GOAL_G, "retained", *second)]), order=2),
    ])
    history = _History(origin)
    real = history._continuations.of
    work = {"queries": 0, "lookups": 0}

    class CountedContinuations(dict):
        def get(self, *args):
            work["lookups"] += 1
            return super().get(*args)

        def items(self):
            for item in super().items():
                work["lookups"] += 1
                yield item

    def counted(*args):
        work["queries"] += 1
        return CountedContinuations(real(*args))

    monkeypatch.setattr(history._continuations, "of", counted)
    expected = frozenset({(s, "node", "node-shared", GOAL_G)})
    assert history.ordered_members(z) == expected
    # Each raw query returns only its source and, for X, S. Comparing every
    # other event would inspect thousands of unrelated source/member pairs.
    count = len(first) + len(second)
    assert work["queries"] == count
    assert work["lookups"] <= 3 * count
    cached = work.copy()
    assert history.ordered_members(z) == expected and work == cached


@pytest.mark.parametrize("family,member,copy", [
    ("node", "node-b", "node-c"),
    ("research_file", file_unit_id(FileAnchor("project"), "b.tex"), file_unit_id(FileAnchor("project"), "c.tex")),
])
def test_an_ordered_removal_drops_the_effective_substitution_but_keeps_its_raw_edge(tmp_path, family, member, copy):
    origin = OriginStore.create(tmp_path / "origin", label="removal", audience="personal")
    h = History(origin)
    unit = GOAL_G if family == "node" else UnitRef(family, member)
    s = h.checkpoint({member: "original"})
    x = h.checkpoint({member: "next"}, provenance=[full(s)])
    rename = IdentityEvent("substitution", family, member, local_ref=copy)
    removal = IdentityEvent("removal", family, member, decision="deleted")
    first = decided(unit, "retained", rename)
    last = decided(unit, "retained", removal)
    z = h.checkpoint({copy: "kept copy"}, provenance=[
        replace(full(s, units=[first]), order=1), replace(full(x, units=[last]), order=2),
    ])
    rows = recorded_dispositions(origin, draft(z), x)
    assert not [event for row in rows for event in row.disposition.events if event.kind == "substitution"]
    answer = held_identities(origin, draft(s), z).held(s, family, member, unit)
    assert answer.side == {member}
    copy_unit = unit if family == "node" else UnitRef(family, copy)
    raw = _Continuations(_History(origin)).of(z, family, copy, copy_unit)
    assert (member, unit) in raw[s]


@pytest.mark.parametrize("reverse", [False, True])
def test_a_receiver_translates_each_concrete_copy_before_effective_replacement(tmp_path, reverse):
    origin, h, _, x, x2, x3, z, _ = _group(tmp_path, reverse)
    w = h.checkpoint({"node-c": "first", "node-d": "second"}, provenance=[full(z)])
    receiver = draft(w, pending(w, units=[decided(GOAL_G, "retained",
        substitution("node-c", "node-r1"), substitution("node-d", "node-r2"))], consideration_seq=1))
    def locals_for(selected, source):
        return {event.local_ref for row in recorded_dispositions(origin, receiver, selected)
                if row.source == source for event in row.disposition.events if event.source_ref == "node-b"}
    assert locals_for(x, x) == {"node-r1"}
    assert locals_for(x3, x) == ({"node-r1"} if reverse else {"node-r2"})
    assert locals_for(x3, x2) == {"node-r2"}


@pytest.mark.parametrize("considered_kind", ["full", "units"])
@pytest.mark.parametrize("equal_scope", [False, True])
def test_a_merged_edge_preserves_adopted_and_considered_coverage_without_a_member_bypass(tmp_path, considered_kind, equal_scope):
    origin = OriginStore.create(tmp_path / "origin", label="scopes", audience="personal")
    h = History(origin)
    s = h.checkpoint({}, scope=("main_agent", "user_notes"))
    member = file_unit_id(FileAnchor("project"), "AGENTS.md")
    copy = file_unit_id(FileAnchor("project"), "AGENTS-copy.md")
    unit = UnitRef("main_agent_file", member)
    row = decided(unit, "retained", IdentityEvent("substitution", "main_agent_file", member, local_ref=copy))
    adopted = ("main_agent",) if equal_scope else ("user_notes",)
    before = draft(s, pending(s, kind=considered_kind, scope=("main_agent",), units=[row], consideration_seq=1), base_scope=adopted)
    scope = tuple(sorted(set(adopted) | {"main_agent"}))
    entry = replace(full(s, scope=scope, units=[row]), order=1,
                    adopted_scope=adopted, considered_scope=("main_agent",), considered_kind=considered_kind)
    z = h.checkpoint({}, scope=scope, provenance=[entry])
    after = draft(z, base_scope=scope)
    assert is_covered(origin, before, s, ("main_agent",)) == is_covered(origin, after, s, ("main_agent",))
    assert is_covered(origin, after, s, ("main_agent",)) == (equal_scope or considered_kind == "full")
    raw = _Continuations(_History(origin))
    assert s not in raw.of(z, "main_agent_file", member, unit)
    assert (member, unit) in raw.of(z, "main_agent_file", copy, UnitRef("main_agent_file", copy))[s]
    assert is_covered(origin, after, s, adopted)
    prior = _History(origin).before_consideration(s, {z: None})
    assert prior.provenance(z) == (full(s, scope=adopted),)


def test_independent_publications_keep_distinct_prior_routes_on_revisit(tmp_path):
    origin = OriginStore.create(tmp_path / "origin", label="prior", audience="personal")
    h = History(origin)
    s = h.checkpoint({"node-a": "source"})
    x = h.checkpoint({"node-a": "later"}, provenance=[full(s)])
    branches = []
    for old, new in (("node-b", "node-c"), ("node-d", "node-e")):
        branches.append(h.checkpoint({old: "prior", new: "later"}, provenance=[
            replace(full(s, units=[decided(GOAL_G, "retained", substitution("node-a", old))]), order=1),
            replace(full(x, units=[decided(GOAL_G, "retained", substitution("node-a", new))]), order=2),
        ]))
    joined = h.checkpoint({}, provenance=[full(branch) for branch in branches])
    rows = draft(joined)
    prior = held_identities(origin, rows, x).before_consideration(x)
    assert prior.held(s, "node", "node-a", GOAL_G).workspace == {"node-b", "node-d"}
