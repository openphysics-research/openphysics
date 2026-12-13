"""Publication regressions through the real Push/Pull/Move Base operations."""
from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.sharing import bookkeeping
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.history import _Continuations, _History, held_identities, recorded_dispositions
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.types import FileAnchor, UnitDisposition, UnitRef
from install_lab import Share, node_rows
from sharing_lab import goal, node


def write(store, path, body):
    target = store.paths.root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def fid(path):
    return file_unit_id(FileAnchor("project"), path)


def answers(preview, answer):
    return {key: answer for key in preview.plan.unresolved if key.startswith("unit:")}


@pytest.mark.parametrize("published", [False, True])
def test_a_plain_keep_both_does_not_redirect_a_third_collaborators_original_file(tmp_path, published):
    share = Share(tmp_path)
    ada, bob, carl = (share.workspace(name) for name in ("Ada", "Bob", "Carl"))
    y = "write-up/y.tex"
    write(ada, y, "original")
    base = share.push(ada)
    share.move_base(bob, base)
    share.move_base(carl, base)
    write(bob, y, "Bob")
    first = share.push(bob)
    write(carl, y, "Carl")
    other = share.push(carl)
    write(ada, y, "Ada")
    preview = share.preview_pull(ada, first)
    share.pull(ada, first, answers(preview, "keep_both"))
    if published:
        share.push(ada)
    preview = share.preview_pull(ada, other)
    assert set(preview.plan.choices) == {f"unit:research_file:{fid(y)}"}
    assert preview.plan.choices[f"unit:research_file:{fid(y)}"].kind == "alternatives"
    assert not preview.plan.substitutions


def test_seed_2003_merged_base_edge_does_not_offer_duplicate_files(tmp_path):
    share = Share(tmp_path)
    ada, carl, dan = (share.workspace(name) for name in ("Ada", "Carl", "Dan"))
    y = "write-up/y.tex"
    write(ada, y, "y0")
    k0 = share.push(ada)
    share.move_base(carl, k0)
    write(ada, y, "Ada's y")
    k1 = share.push(ada)
    write(dan, y, "Dan's own y")
    preview = share.preview_pull(dan, k1)
    share.pull(dan, k1, answers(preview, "keep_both"))
    share.pull(carl, k1)
    kept = f"write-up/y_{k1[:8]}.tex"
    write(dan, kept, "Dan's revision of Ada's y")
    k2 = share.push(ada)
    write(ada, y, "Ada's y, second")
    preview = share.preview_move_base(dan, k2)
    share.move_base(dan, k2, answers(preview, "workspace"))
    k3 = share.push(ada)
    k4 = share.push(dan)
    share.pull(carl, k4)
    preview = share.preview_pull(carl, k3)
    share.pull(carl, k3, answers(preview, "workspace"))
    k5 = share.push(carl)
    preview = share.preview_pull(dan, k5)
    assert not preview.plan.choices
    raw = _Continuations(_History(share.origin))
    assert raw.of(k4, "research_file", fid(y), UnitRef("research_file", fid(y))) == {k4: frozenset({(fid(y), UnitRef("research_file", fid(y)))})}
    assert raw.of(k4, "research_file", fid(kept), UnitRef("research_file", fid(kept)))[k2] == {(fid(y), UnitRef("research_file", fid(y)))}


def test_push_projects_missing_sources_locally_and_fences_a_chronology_only_change(tmp_path, monkeypatch):
    share = Share(tmp_path)
    store = share.workspace("Ada")
    def consider(source):
        return bookkeeping.record_consideration(store, share.origin_id, source_checkpoint=source,
            kind="full", scope=(), revisit=False, units=())
    consider("a" * 64)
    consider("b" * 64)
    def forbidden(*args, **kwargs):
        raise AssertionError("Push must not read an absent source manifest")
    monkeypatch.setattr(share.origin, "read_checkpoint", forbidden)
    attempt = prepare_push(store, store.paths, share.origin, collaborator_name="Ada", scope=())
    assert {entry.source: entry.order for entry in attempt.manifest.provenance} == {"a" * 64: 1, "b" * 64: 2}
    consider("a" * 64)
    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, share.origin, attempt.attempt_id)


def _events(share, draft, selected, source):
    return {
        (event.source_ref, event.local_ref)
        for record in recorded_dispositions(share.origin, draft, selected)
        if record.source == source
        for event in record.disposition.events
        if event.kind == "substitution"
    }


def test_two_pending_node_decisions_keep_their_effect_after_actual_push(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada, dan = share.workspace("Ada"), share.workspace("Dan")
    g = goal(ada, "G")
    a = node(ada, "A", "A0", g)
    share.move_base(dan, share.push(ada))
    node(dan, "A", "Dan A", g, update=True)
    s = share.push(dan)
    node(ada, "A", "Ada A", g, update=True)
    share.pull(ada, s, {f"unit:node:{a}": "keep_both"})
    copy = next(row["uid"] for row in node_rows(ada).values() if row["content"] == "Dan A")
    label = next(row["label"] for row in node_rows(ada).values() if row["uid"] == copy)
    node(ada, label, "Ada revision 1", g, update=True)
    x = share.push(ada)
    node(dan, "A", "Dan A2", g, update=True)
    share.pull(dan, x, {f"unit:node:{a}": "keep_both"})
    first = next(row["uid"] for row in node_rows(dan).values() if row["content"] == "Ada revision 1")
    first_label = next(row["label"] for row in node_rows(dan).values() if row["uid"] == first)
    node(ada, label, "Ada revision 2", g, update=True)
    x2 = share.push(ada)
    node(dan, first_label, "Dan revision of first copy", g, update=True)
    share.pull(dan, x2, {f"unit:node:{first}": "keep_both"})
    second = next(row["uid"] for row in node_rows(dan).values() if row["content"] == "Ada revision 2")
    node(ada, label, "Ada revision 3", g, update=True)
    x3 = share.push(ada)
    before = share.preview_pull(dan, x3)
    expected = {(choice_id, choice.kind) for choice_id, choice in before.plan.choices.items()}
    assert expected == {(f"unit:node:{second}", "update")}, {
        "original": a, "source_copy": copy, "first": first, "second": second,
        "holdings": dict(held_identities(share.origin, share.draft(dan), x3).named),
    }
    assert before.plan.unresolved == ()
    pending = share.draft(dan)
    assert (copy, first) in _events(share, pending, x, x)
    assert (copy, second) in _events(share, pending, x3, x)
    revisits = {source: share.preview_pull(dan, source, revisit=True).plan for source in (x, x2)}

    published = share.push(dan)

    after = share.preview_pull(dan, x3)
    assert {(key, choice.kind) for key, choice in after.plan.choices.items()} == expected
    assert after.plan.unresolved == ()
    assert (copy, first) in _events(share, share.draft(dan), x, x)
    assert (copy, second) in _events(share, share.draft(dan), x3, x)
    assert {first, second} <= {row["uid"] for row in node_rows(dan).values()}
    for source, old in revisits.items():
        new = share.preview_pull(dan, source, revisit=True).plan
        assert new.choices == old.choices and new.unresolved == old.unresolved
    third = share.workspace("Third")
    share.move_base(third, published)
    assert {(key, choice.kind) for key, choice in share.preview_pull(third, x3).plan.choices.items()} == expected
    # Raw authored targets remain in the ordinary published manifest.
    manifest = share.origin.read_checkpoint(published).manifest
    authored = {
        entry.source: {(event.source_ref, event.local_ref)
                       for unit in entry.units for event in unit.events}
        for entry in manifest.provenance
    }
    assert (copy, first) in authored[x] and (copy, second) in authored[x2]


def test_two_pending_file_decisions_keep_paths_and_defaults_after_push(tmp_path):
    share = Share(tmp_path)
    ada, dan = share.workspace("Ada"), share.workspace("Dan")
    def write(store, path, body):
        target = store.paths.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    def identity(path):
        return file_unit_id(FileAnchor(kind="project"), path)
    path = "write-up/y.tex"
    write(dan, path, "Dan y\n")
    s = share.push(dan)
    write(ada, path, "Ada y\n")
    share.pull(ada, s, {f"unit:research_file:{identity(path)}": "keep_both"})
    copy = f"write-up/y_{s[:8]}.tex"
    write(ada, copy, "Ada revision 1\n")
    x = share.push(ada)
    write(dan, path, "Dan revision\n")
    share.pull(dan, x, {f"unit:research_file:{identity(path)}": "keep_both"})
    first = f"write-up/y_{s[:8]}_{x[:8]}.tex"
    write(ada, copy, "Ada revision 2\n")
    x2 = share.push(ada)
    write(dan, first, "Dan revised first\n")
    share.pull(dan, x2, {f"unit:research_file:{identity(first)}": "keep_both"})
    second = f"write-up/y_{s[:8]}_{x2[:8]}.tex"
    write(ada, copy, "Ada revision 3\n")
    x3 = share.push(ada)
    before = share.preview_pull(dan, x3).plan
    assert before.unresolved == ()
    assert {(key, choice.kind) for key, choice in before.choices.items()} == {(f"unit:research_file:{identity(second)}", "update")}
    revisits = {source: share.preview_pull(dan, source, revisit=True).plan for source in (x, x2)}
    share.push(dan)
    after = share.preview_pull(dan, x3).plan
    assert after.choices == before.choices and after.unresolved == ()
    for source, previous in revisits.items():
        current = share.preview_pull(dan, source, revisit=True).plan
        assert current.choices == previous.choices and current.unresolved == previous.unresolved
    assert (dan.paths.root / first).read_text() == "Dan revised first\n"
    share.pull(dan, x3)
    assert (dan.paths.root / second).read_text() == "Ada revision 3\n"
    assert (dan.paths.root / first).read_text() == "Dan revised first\n"



def test_a_partial_push_projects_roles_and_retains_the_unpublished_remainder(tmp_path):
    share = Share(tmp_path, audience="personal")
    store = share.workspace("ours")
    source = "a" * 64
    bookkeeping.adopt_base(store, share.origin_id, source, base_scope=("user_notes",))
    units = tuple(UnitDisposition(
        UnitRef(family, file_unit_id(FileAnchor(kind="project"), path)), "retained",
    ) for family, path in (("main_agent_file", "AGENTS.md"), ("user_note_file", "notes/n.md")))
    bookkeeping.record_consideration(store, share.origin_id, source_checkpoint=source,
        kind="units", scope=("main_agent", "user_notes"), revisit=False, units=units)
    published = share.push(store, scope=("main_agent",))
    manifest = share.origin.read_checkpoint(published).manifest
    assert manifest.provenance[0].adopted_scope == ()
    assert manifest.provenance[0].considered_scope == ("main_agent",)
    assert manifest.provenance[0].considered_kind == "units"
    assert manifest.provenance[0].order == 1
    assert manifest.provenance[0].kind == "full"
    assert manifest.provenance[0].units == (units[0],)
    (remaining,) = share.draft(store).pending_sources
    assert remaining.scope == ("user_notes",) and remaining.units == (units[1],)
    assert remaining.research_published
    later = share.push(store, scope=("user_notes",))
    carried = share.origin.read_checkpoint(later).manifest
    remaining_entry = next(row for row in carried.provenance if row.source == source)
    assert remaining_entry.scope == ("user_notes",) and remaining_entry.order == 1
    assert share.draft(store).pending_sources == ()
