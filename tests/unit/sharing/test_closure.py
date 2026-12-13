"""Complete-Goal closure: the least fixed point, and the Move Base seed.

Per the sharing contract's §"Complete-Goal closure" and the sharing design's
section 6: **D** follows the `dependencies` edges over the nodes in the set,
**H** completes every Goal a member belongs to, and the required contribution is
the least fixed point of `Sₙ₊₁ = H(D(Sₙ))`. Completion introduces siblings whose
own dependencies lie outside the set, so one dependency expansion followed by one
Goal expansion does not suffice. The result is stated in contribution units, with
every dependent family following its subject.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.common import normalize_label
from openphysics.errors import ValidationError
from openphysics.project import ProjectPaths
from openphysics.sharing import capture as capture_module
from openphysics.sharing import closure
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.closure import contribution_closure, move_base_seed
from openphysics.sharing.families import FAMILY_NAMES
from openphysics.sharing.materialize import materialize
from openphysics.sharing.types import (
    CaptureContext,
    Checkpoint,
    Disposition,
    FileAnchor,
    Materialization,
    OriginDraft,
    PendingSource,
    UnitDisposition,
    UnitRef,
)
from openphysics.store import ensure_project

import checkpoint_lab
from sharing_lab import Lab


# --- fixture helpers ------------------------------------------------------


def _context(project_root: Path, *, scope: tuple[str, ...] = ()) -> CaptureContext:
    return CaptureContext(
        store=ensure_project(project_root),
        paths=ProjectPaths(project_root),
        scope=scope,
    )


def _goal(store, label: str) -> str:
    return store.target_create(label=label, deliverables=["a deliverable"])["id"]


def _stable(store, label: str, target: str, dependencies: list[str] | None = None):
    return store.store_node(
        label=label,
        description=f"{label} description",
        content=r"\alpha",
        dependencies=dependencies or [],
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        target=target,
        actor="human",
    )


def _uid(store, label: str) -> str:
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            "SELECT uid FROM nodes WHERE label = ?", (normalize_label(label),)
        ).fetchone()["uid"]


def _retarget(store, label: str, target: str) -> None:
    """Move one node's Goal directly.

    The writers keep a Stage's prenode and its products in the Stage's own Goal,
    so the contract's separate prenode and product clauses are exercised over a
    row written straight into the table.
    """

    with store._write_transaction() as connection:
        connection.execute(
            "UPDATE nodes SET target_id = ? WHERE label = ?", (target, label)
        )


def _chain(store) -> dict[str, str]:
    """Four Goals whose closure needs three alternations of D and H.

    `Alpha seed` has no dependencies at all, so D over the seed adds nothing;
    completing Alpha introduces the sibling that reaches Beta, and completing
    Beta introduces the sibling that reaches Gamma. Delta only *depends on*
    Alpha's seed, and dependencies are followed forwards, so nothing reaches it.
    """

    goals = {
        name: _goal(store, name)
        for name in ("Alpha", "Beta", "Gamma", "Delta")
    }
    _stable(store, "Gamma root", goals["Gamma"])
    _stable(store, "Gamma sibling", goals["Gamma"])
    _stable(store, "Beta bridge", goals["Beta"])
    _stable(store, "Beta sibling", goals["Beta"], dependencies=["Gamma root"])
    _stable(store, "Alpha seed", goals["Alpha"])
    _stable(store, "Alpha sibling", goals["Alpha"], dependencies=["Beta bridge"])
    _stable(store, "Delta consumer", goals["Delta"], dependencies=["Alpha seed"])
    _stable(store, "Delta spare", goals["Delta"])
    return goals


# --- the fixed point ------------------------------------------------------


def test_the_closure_alternates_until_the_set_stops_growing(
    project_root: Path,
) -> None:
    context = _context(project_root)
    goals = _chain(context.store)

    units = contribution_closure(
        context, [UnitRef("node", _uid(context.store, "Alpha seed"))]
    )

    assert units == tuple(
        sorted(
            (
                UnitRef("goal", goals["Alpha"]),
                UnitRef("goal", goals["Beta"]),
                UnitRef("goal", goals["Gamma"]),
            ),
            key=lambda ref: (ref.family, ref.unit_id),
        )
    )


def test_the_disjoint_goal_is_not_pulled_in(project_root: Path) -> None:
    """Delta's node depends on the seed; the seed does not depend on Delta."""

    context = _context(project_root)
    goals = _chain(context.store)

    units = contribution_closure(
        context, [UnitRef("node", _uid(context.store, "Alpha seed"))]
    )

    assert UnitRef("goal", goals["Delta"]) not in units


def test_seeding_the_far_goal_reaches_neither_of_its_consumers(
    project_root: Path,
) -> None:
    """H completes the seeded Goal; D adds what its nodes require, not what
    requires them."""

    context = _context(project_root)
    goals = _chain(context.store)

    units = contribution_closure(context, [UnitRef("goal", goals["Gamma"])])

    assert units == (UnitRef("goal", goals["Gamma"]),)


def test_a_stage_carries_its_prenode_and_its_products(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    host = _goal(store, "Host")
    prenode_home = _goal(store, "Prenode home")
    product_home = _goal(store, "Product home")
    draft = store.store_prenode(
        label_stem="host_stage", description="d", content="c", target=host
    )
    handle = draft.draft.draft_handle
    prenode_label = draft.node.label
    store.store_node(
        label="Host product",
        description="the curated product",
        content=r"\beta",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        draft_handle=handle,
        actor="human",
        override_review=True,
    )
    _retarget(store, prenode_label, prenode_home)
    _retarget(store, normalize_label("Host product"), product_home)

    units = contribution_closure(context, [UnitRef("goal", host)])

    assert units == tuple(
        sorted(
            (
                UnitRef("goal", host),
                UnitRef("goal", prenode_home),
                UnitRef("goal", product_home),
            ),
            key=lambda ref: (ref.family, ref.unit_id),
        )
    )


def test_a_paper_reference_is_not_a_dependency(project_root: Path) -> None:
    """D follows `dependencies`; a `paper_references` citation is a snapshot and
    carries no literature entry into the contribution."""

    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Cited work")
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "A cited derivation",
            "authors": ["S. Smith"],
        }
    )
    store.store_node(
        label="Citing node",
        description="cites a paper",
        content=r"\gamma",
        paper_references=["Smith:2024ab:gauge.tex:42"],
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        target=goal,
        actor="human",
    )
    units = contribution_closure(
        context, [UnitRef("node", _uid(store, "Citing node"))]
    )

    assert units == (UnitRef("goal", goal),)


def test_a_seed_naming_absent_material_contributes_nothing(
    project_root: Path,
) -> None:
    context = _context(project_root)
    _chain(context.store)

    units = contribution_closure(
        context,
        [
            UnitRef("node", "node-000000000000dead"),
            UnitRef("goal", "target-000000000000dead"),
            UnitRef("guidance_entry", "guidance-absent"),
        ],
    )

    assert units == ()


# --- dependents follow their subjects -------------------------------------


def test_node_dependents_follow_their_node(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Subject goal")
    _stable(store, "Subject node", goal)
    subject = _uid(store, "Subject node")

    store.annotate_node(label="Subject node", content="an annotation")
    store.record_provenance(
        label="Subject node",
        backend="sympy",
        input_text="simplify(x)",
        output_text="x",
    )
    store.flag_node(label="Subject node", reason="a concern")
    judgment = store.judge_node(
        label="Subject node", verdict="WARNING", feedback="needs work"
    )
    store.propose_node_edit(
        label="Subject node", content=r"\delta", rationale="tidier"
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        annotation = connection.execute(
            "SELECT uid FROM node_annotations"
        ).fetchone()["uid"]
        provenance = connection.execute("SELECT uid FROM provenance").fetchone()["uid"]
        flag_event = connection.execute("SELECT uid FROM flag_history").fetchone()["uid"]
        proposal_uid = connection.execute(
            "SELECT uid FROM node_edit_proposals"
        ).fetchone()["uid"]

    seeds = (
        UnitRef("node_assessment", subject),
        UnitRef("node_annotation", annotation),
        UnitRef("node_provenance", provenance),
        UnitRef("flag_event", flag_event),
        UnitRef("node_review_judgment", judgment["judgment_id"]),
        UnitRef("node_edit_proposal", proposal_uid),
    )
    for seed in seeds:
        assert contribution_closure(context, [seed]) == (
            UnitRef("goal", goal),
        ), seed


def test_goal_dependents_follow_their_goal(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Loop goal")
    draft = store.store_prenode(
        label_stem="loop_stage", description="d", content="c", target=goal
    )
    handle = draft.draft.draft_handle
    brief = store.upsert_communication(
        kind="brief", role_set="derivation", target_id=goal, revision=0, round=1
    )
    verdict = store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set="critic",
        verdict="WARNING",
        feedback="not yet",
    )
    store.stage_target_pending_edit(
        goal, fields={"deliverables": ["a revised deliverable"]}
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        stage_uid = connection.execute(
            "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
        ).fetchone()["uid"]

    for seed in (
        UnitRef("stage", stage_uid),
        UnitRef("goal_edit_proposal", goal),
        UnitRef("communication", brief["id"]),
        UnitRef("product_judgment", verdict["judgment_id"]),
    ):
        assert contribution_closure(context, [seed]) == (
            UnitRef("goal", goal),
        ), seed


def test_a_product_judgment_follows_its_product_by_kind(project_root: Path) -> None:
    """A write-up file verdict follows the file's own unit, a literature note's
    the literature entry holding the note, a code directory's the Goal of the
    round that named it, and a target completion's the Goal it judged; a note
    in a folder no paper here holds follows its round's Goal (sharing contract,
    §"Complete-Goal closure")."""
    from openphysics.sharing.canonical import file_unit_id
    from openphysics.store.product_judgments import Product

    context = _context(project_root)
    store = context.store
    worked = _goal(store, "Worked goal")
    completed = _goal(store, "Completed goal")
    store.upsert_paper_metadata(
        {"inspire_texkey": "Smith:2024ab", "title": "A read", "authors": ["S. Smith"]}
    )
    with store._connect() as connection:
        folder = connection.execute("SELECT folder FROM papers").fetchone()[0]
    note = f"literature/{folder}/reading.md"
    stray = "literature/no-such-paper/reading.md"
    for relative in ("write-up/section.md", note, stray, "code/Worked-goal.0/solver.py"):
        (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (project_root / relative).write_text("the product", encoding="utf-8")

    def judge(kind: str, ref: str, goal: str) -> str:
        return store.judge_product(
            product_kind=kind,
            product_ref=ref,
            hash=store.live_product_hash(Product(kind=kind, ref=ref)),
            critic_role_set="writer-critic",
            verdict="NOISSUE",
            feedback="stands",
            round=0,
            target_id=goal,
            revision=0,
        )["judgment_id"]

    expected = {
        judge("file", "write-up/section.md", worked): UnitRef(
            "research_file", file_unit_id(FileAnchor(kind="project"), "write-up/section.md")
        ),
        judge("file", note, worked): UnitRef("literature_entry", "texkey:Smith:2024ab"),
        judge("file", stray, worked): UnitRef("goal", worked),
        judge("directory", "code/Worked-goal.0", worked): UnitRef("goal", worked),
        judge("target_completion", completed, completed): UnitRef("goal", completed),
    }
    for judgment_id, unit in expected.items():
        assert contribution_closure(
            context, [UnitRef("product_judgment", judgment_id)]
        ) == (unit,), unit


def test_a_verdict_on_a_note_whose_paper_the_scope_omits_follows_its_round(
    project_root: Path,
) -> None:
    """A literature note of a do-not-build paper under a scope without
    `restricted_literature` follows its round's Goal, which the scope carries;
    under that key it follows the restricted entry (sharing contract,
    §"Complete-Goal closure")."""
    from openphysics.store.product_judgments import Product

    store = ensure_project(project_root)
    worked = _goal(store, "Worked goal")
    row = store.upsert_paper_metadata(
        {"doi": "10.1/r", "title": "A read", "authors": ["S. Smith"], "build_policy": "do_not_build"}
    )
    note = f"literature/{row['folder']}/reading.md"
    (project_root / note).parent.mkdir(parents=True, exist_ok=True)
    (project_root / note).write_text("the product", encoding="utf-8")
    verdict = store.judge_product(
        product_kind="file",
        product_ref=note,
        hash=store.live_product_hash(Product(kind="file", ref=note)),
        critic_role_set="writer-critic",
        verdict="NOISSUE",
        feedback="stands",
        round=0,
        target_id=worked,
        revision=0,
    )["judgment_id"]
    seed = [UnitRef("product_judgment", verdict)]

    assert contribution_closure(_context(project_root), seed) == (UnitRef("goal", worked),)
    assert contribution_closure(
        _context(project_root, scope=("restricted_literature",)), seed
    ) == (UnitRef("restricted_literature_entry", "doi:10.1/r"),)


def test_a_targetless_communication_follows_the_project(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    relay = store.upsert_communication(kind="brief", role_set="derivation")

    units = contribution_closure(context, [UnitRef("communication", relay["id"])])

    assert units == (UnitRef("research_context", "project"),)


def test_a_change_event_follows_its_subject(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Audited goal")
    _stable(store, "Audited node", goal)
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Jones:2023xy",
            "title": "An audited paper",
            "authors": ["J. Jones"],
        }
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        rows = {
            (row["target_kind"], row["operation"]): row["uid"]
            for row in connection.execute(
                "SELECT uid, target_kind, operation FROM change_log"
            )
        }
    node_event = next(uid for (kind, _op), uid in rows.items() if kind == "node")
    goal_event = next(uid for (kind, _op), uid in rows.items() if kind == "target")
    paper_event = next(uid for (kind, _op), uid in rows.items() if kind == "paper")

    assert contribution_closure(context, [UnitRef("change_event", node_event)]) == (
        UnitRef("goal", goal),
    )
    assert contribution_closure(context, [UnitRef("change_event", goal_event)]) == (
        UnitRef("goal", goal),
    )
    assert contribution_closure(context, [UnitRef("change_event", paper_event)]) == (
        UnitRef("literature_entry", "texkey:Jones:2023xy"),
    )


def test_a_cluster_graph_travels_when_any_member_does(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Clustered goal")
    other = _goal(store, "Unclustered goal")
    _stable(store, "Clustered node", goal)
    _stable(store, "Unclustered node", other)
    store.store_cluster_node(
        cluster_id="cluster:horizon", member_ids=["Clustered node"]
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        graph_uid = connection.execute("SELECT uid FROM cluster_graphs").fetchone()[
            "uid"
        ]

    carried = contribution_closure(
        context, [UnitRef("node", _uid(store, "Clustered node"))]
    )
    untouched = contribution_closure(
        context, [UnitRef("node", _uid(store, "Unclustered node"))]
    )

    assert UnitRef("cluster_graph", graph_uid) in carried
    assert UnitRef("cluster_graph", graph_uid) not in untouched


def test_a_cluster_node_seed_carries_its_graph(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    goal = _goal(store, "Clustered goal")
    _stable(store, "Clustered node", goal)
    store.store_cluster_node(
        cluster_id="cluster:horizon", member_ids=["Clustered node"]
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        cluster_uid = connection.execute("SELECT uid FROM cluster_nodes").fetchone()[
            "uid"
        ]
        graph_uid = connection.execute("SELECT uid FROM cluster_graphs").fetchone()[
            "uid"
        ]

    units = contribution_closure(context, [UnitRef("cluster_node", cluster_uid)])

    assert units == (UnitRef("cluster_graph", graph_uid),)


def test_independently_authored_objects_are_carried_as_themselves(
    project_root: Path,
) -> None:
    context = _context(project_root)
    store = context.store
    store.update_project_guidance(
        [{"title": "A lesson", "content": "Keep the units honest."}]
    )
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "A buildable paper",
            "authors": ["S. Smith"],
        }
    )
    with store._connect() as connection:
        connection.row_factory = sqlite3.Row
        entry_id = connection.execute(
            "SELECT id FROM project_guidance_entries"
        ).fetchone()["id"]

    units = contribution_closure(
        context,
        [
            UnitRef("guidance_entry", entry_id),
            UnitRef("literature_entry", "texkey:Smith:2024ab"),
            UnitRef("record_directory", ".openphysics/record/code/round-1"),
            UnitRef("research_context", "project"),
        ],
    )

    assert units == tuple(
        sorted(
            (
                UnitRef("guidance_entry", entry_id),
                UnitRef("literature_entry", "texkey:Smith:2024ab"),
                UnitRef("record_directory", ".openphysics/record/code/round-1"),
                UnitRef("research_context", "project"),
            ),
            key=lambda ref: (ref.family, ref.unit_id),
        )
    )


def test_a_restricted_paper_publishes_under_the_restricted_family(
    project_root: Path,
) -> None:
    context = _context(project_root, scope=("restricted_literature",))
    store = context.store
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "A restricted paper",
            "authors": ["S. Smith"],
        }
    )
    store.update_paper(
        {"inspire_texkey": "Smith:2024ab"}, set_build_policy="do_not_build"
    )

    assert contribution_closure(
        context, [UnitRef("restricted_literature_entry", "texkey:Smith:2024ab")]
    ) == (UnitRef("restricted_literature_entry", "texkey:Smith:2024ab"),)
    assert (
        contribution_closure(
            context, [UnitRef("literature_entry", "texkey:Smith:2024ab")]
        )
        == ()
    )


def test_an_optional_family_outside_the_scope_is_dropped(project_root: Path) -> None:
    context = _context(project_root)
    store = context.store
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "A restricted paper",
            "authors": ["S. Smith"],
        }
    )
    store.update_paper(
        {"inspire_texkey": "Smith:2024ab"}, set_build_policy="do_not_build"
    )

    assert (
        contribution_closure(
            context, [UnitRef("restricted_literature_entry", "texkey:Smith:2024ab")]
        )
        == ()
    )


def test_the_closure_takes_the_paper_rules_from_literature_entry(
    project_root: Path,
) -> None:
    """R12: the closure names a paper by the `literature_entry` module's identity
    rule and places it by that module's build-policy split, which the two
    literature families publish under."""

    from openphysics.sharing.families import family_for, literature_entry

    for policy, name in literature_entry.FAMILY_BY_POLICY.items():
        assert family_for(name).build_policy == policy
    assert closure.FAMILY_BY_POLICY is literature_entry.FAMILY_BY_POLICY
    assert closure.citation_identity is literature_entry.citation_identity


def test_a_family_that_carries_no_contribution_unit_is_silent(
    project_root: Path,
) -> None:
    context = _context(project_root)
    _chain(context.store)

    assert (
        contribution_closure(
            context,
            [
                UnitRef("attribution_session", "session-1"),
                UnitRef("attribution_delegation", "delegation-1"),
                UnitRef("operational_preferences", "project"),
                UnitRef("presentation_state", "project"),
                UnitRef("workspace_bookkeeping", "origin-1"),
            ],
        )
        == ()
    )


def test_an_unknown_family_is_refused(project_root: Path) -> None:
    context = _context(project_root)
    ensure_project(project_root)

    with pytest.raises(ValidationError):
        contribution_closure(context, [UnitRef("not_a_family", "x")])


def test_every_published_family_has_a_seed_rule(project_root: Path) -> None:
    """A family added to the registry without a rule here fails loudly rather
    than dropping its material from a contribution."""

    context = _context(project_root, scope=tuple(_ALL_SCOPE_KEYS))
    ensure_project(project_root)

    for family in FAMILY_NAMES:
        contribution_closure(context, [UnitRef(family, _seed_id(family))])


_ALL_SCOPE_KEYS = (
    "preferences",
    "user_notes",
    "main_agent",
    "restricted_literature",
    "presentation",
    "bookkeeping",
)

_FILE_FAMILIES = (
    "research_file",
    "user_note_file",
    "main_agent_file",
    "restricted_literature_file",
)


def _seed_id(family: str) -> str:
    if family == "restricted_literature_file":
        return file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:X:2024"), "n.md")
    if family in _FILE_FAMILIES:
        return file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")
    return "absent"


# --- the Move Base seed ---------------------------------------------------


@pytest.fixture()
def sides(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The payloads each side of the seed comparison holds, as the test states
    them: ``local`` for the workspace, ``base`` for the base, each by family and
    unit id, in the shape the Diff reads them in."""

    held: dict[str, dict] = {"local": {}, "base": {}}
    monkeypatch.setattr(closure, "comparable_workspace", lambda store, paths, scope: "local")
    monkeypatch.setattr(closure, "comparable_checkpoint", lambda materialization, scope: "base")
    monkeypatch.setattr(closure, "state_payloads", lambda state: held[state])
    return held


def _draft(
    *units: tuple[str, str, Disposition], base_scope: tuple[str, ...] = ()
) -> OriginDraft:
    return OriginDraft(
        origin_id="origin-3f9c1a7b04e2d856",
        base_checkpoint="base",
        base_scope=base_scope,  # type: ignore[arg-type]
        pending_sources=(
            PendingSource(
                pending_source_id="psrc-1",
                source_checkpoint="source",
                kind="full",
                units=tuple(
                    UnitDisposition(
                        unit=UnitRef(family, unit_id), disposition=disposition
                    )
                    for family, unit_id, disposition in units
                ),
            ),
        )
        if units
        else (),
    )


def _base(*, scope: tuple[str, ...] = ()) -> Materialization:
    """A base whose payloads the ``sides`` fixture states, under ``scope``."""
    manifest = checkpoint_lab.a_manifest(scope=scope)
    return Materialization(
        root="/base",
        db_path="/base/materialized.db",
        checkpoint=Checkpoint(checkpoint_id="base", manifest=manifest),
        origin=None,  # type: ignore[arg-type]
        source_key=(),
    )


_INTRO = file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")


def test_with_no_base_every_unit_in_scope_seeds_the_closure(
    project_root: Path, sides: dict
) -> None:
    context = _context(project_root)
    ensure_project(project_root)
    sides["local"] = {
        "goal": {"target-aaaa": {"v": 1}},
        "guidance_entry": {"guidance-1": {"v": 2}},
        "research_file": {_INTRO: {"object": "h3"}},
        "record_directory": {".openphysics/record/code/round-1": {"entries": []}},
    }

    seed = move_base_seed(context, _draft(), None)

    assert seed == tuple(
        sorted(
            (
                UnitRef("goal", "target-aaaa"),
                UnitRef("guidance_entry", "guidance-1"),
                UnitRef("research_file", _INTRO),
                UnitRef("record_directory", ".openphysics/record/code/round-1"),
            ),
            key=lambda ref: (ref.family, ref.unit_id),
        )
    )


def test_only_the_units_that_differ_from_the_base_seed_the_closure(
    project_root: Path, sides: dict
) -> None:
    context = _context(project_root)
    ensure_project(project_root)
    sides["local"] = {
        "goal": {
            "target-same": {"v": 1},
            "target-edited": {"v": "local"},
            "target-added": {"v": 3},
        }
    }
    sides["base"] = {
        "goal": {
            "target-same": {"v": 1},
            "target-edited": {"v": "base"},
            "target-removed": {"v": 4},
        }
    }

    seed = move_base_seed(context, _draft(), _base())

    assert seed == (
        UnitRef("goal", "target-added"),
        UnitRef("goal", "target-edited"),
    )


def test_a_pending_boundary_keeps_carrying_a_unit_that_equals_the_base(
    project_root: Path, sides: dict
) -> None:
    """The workspace can equal the base while a decision about a source stands:
    the boundary's units seed the closure anyway (design section 10, item 4)."""

    context = _context(project_root)
    ensure_project(project_root)
    sides["local"] = {"goal": {"target-same": {"v": 1}}}
    sides["base"] = {"goal": {"target-same": {"v": 1}}}
    base = _base()

    assert move_base_seed(context, _draft(), base) == ()
    assert move_base_seed(
        context, _draft(("goal", "target-same", "rejected")), base
    ) == (UnitRef("goal", "target-same"),)


def test_a_boundary_unit_the_workspace_no_longer_holds_is_not_seeded(
    project_root: Path, sides: dict
) -> None:
    context = _context(project_root)
    ensure_project(project_root)

    seed = move_base_seed(
        context, _draft(("goal", "target-deleted", "retained")), _base()
    )

    assert seed == ()


def test_a_category_the_base_was_not_adopted_under_seeds_as_a_candidate(
    project_root: Path, sides: dict
) -> None:
    """The draft covers its base only within `base_scope`, the scope it was
    adopted under: a base whose own scope carries the family, adopted under a
    scope that did not, supplies no clean comparison for it."""
    context = _context(project_root, scope=("user_notes",))
    ensure_project(project_root)
    note = file_unit_id(FileAnchor(kind="project"), "user-notes/plan.md")
    sides["local"] = {"user_note_file": {note: {"object": "h1"}}}
    sides["base"] = {"user_note_file": {note: {"object": "h1"}}}

    assert move_base_seed(context, _draft(), _base(scope=())) == (
        UnitRef("user_note_file", note),
    )
    assert move_base_seed(context, _draft(), _base(scope=("user_notes",))) == (
        UnitRef("user_note_file", note),
    )
    assert move_base_seed(
        context, _draft(base_scope=("user_notes",)), _base(scope=("user_notes",))
    ) == ()


def test_the_seed_compares_published_objects_without_staging_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seed reads the workspace as the Diff does, hashing its files with no
    byte copy staged (ruling R12), and the base through its materialization."""

    lab = Lab(tmp_path)
    store = lab.project("workspace")
    (store.paths.root / "write-up").mkdir()
    (store.paths.root / "write-up" / "intro.tex").write_text("first", encoding="utf-8")
    (store.paths.root / "write-up" / "methods.tex").write_text("kept", encoding="utf-8")
    base = materialize(lab.origin, lab.publish(store), store.paths)
    (store.paths.root / "write-up" / "intro.tex").write_text("second", encoding="utf-8")

    def staging_capture(*args: object, **kwargs: object) -> None:
        raise AssertionError("the Move Base seed staged a byte copy")

    monkeypatch.setattr(capture_module, "capture", staging_capture)
    context = CaptureContext(store=store, paths=store.paths, scope=())

    assert move_base_seed(context, _draft(), base) == (UnitRef("research_file", _INTRO),)


def test_the_seed_feeds_the_closure(project_root: Path, sides: dict) -> None:
    """Move Base's seed and the closure compose: the differing Goal's whole
    dependency and completion closure is what gets carried."""

    context = _context(project_root)
    goals = _chain(context.store)
    sides["local"] = {"goal": {goals["Alpha"]: {"v": "local"}, goals["Delta"]: {"v": "delta"}}}
    sides["base"] = {"goal": {goals["Alpha"]: {"v": "base"}, goals["Delta"]: {"v": "delta"}}}

    seed = move_base_seed(context, _draft(), _base())
    units = contribution_closure(context, seed)

    assert seed == (UnitRef("goal", goals["Alpha"]),)
    assert units == tuple(
        sorted(
            (
                UnitRef("goal", goals["Alpha"]),
                UnitRef("goal", goals["Beta"]),
                UnitRef("goal", goals["Gamma"]),
            ),
            key=lambda ref: (ref.family, ref.unit_id),
        )
    )


def test_one_dependency_pass_and_one_completion_pass_do_not_suffice(
    project_root: Path,
) -> None:
    """The design's sibling case, computed independently.

    `H(D(S₀))` over the seed reaches Alpha alone. The fixed point reaches Beta
    and Gamma, each through a sibling that completion introduced.
    """

    context = _context(project_root)
    goals = _chain(context.store)
    seed = _uid(context.store, "Alpha seed")

    with context.store._connect() as connection:
        connection.row_factory = sqlite3.Row
        # D({seed}): the seed and what it requires.
        after_d = {seed} | {
            row["uid"]
            for row in connection.execute(
                "SELECT required.uid AS uid FROM dependencies AS edge "
                "JOIN nodes AS dependent ON dependent.node_id = edge.node_id "
                "JOIN nodes AS required ON required.node_id = edge.depends_on_node_id "
                "WHERE dependent.uid = ?",
                (seed,),
            )
        }
        # H(D({seed})): the Goals those nodes belong to.
        one_pass_goals = {
            row["target_id"]
            for row in connection.execute(
                "SELECT target_id FROM nodes WHERE uid IN "
                f"({','.join('?' * len(after_d))})",
                tuple(sorted(after_d)),
            )
        }

    assert one_pass_goals == {goals["Alpha"]}
    assert {
        ref.unit_id for ref in contribution_closure(context, [UnitRef("node", seed)])
    } == {goals["Alpha"], goals["Beta"], goals["Gamma"]}


def test_the_expansion_reads_its_frontiers_in_chunks(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frontier wider than one `IN` list is read in several, with the same
    result."""

    context = _context(project_root)
    goals = _chain(context.store)
    monkeypatch.setattr(closure, "_CHUNK", 1)

    units = contribution_closure(
        context, [UnitRef("node", _uid(context.store, "Alpha seed"))]
    )

    assert {ref.unit_id for ref in units} == {
        goals["Alpha"],
        goals["Beta"],
        goals["Gamma"],
    }


def test_a_file_follows_the_anchor_it_hangs_from(project_root: Path) -> None:
    """A `project`-anchored file is a contribution unit of its own; a
    `working_dir` file's Goal covers it, and a `paper_dir` note file's literature
    entry covers it (sharing contract, §"Contribution units")."""

    context = _context(project_root, scope=("restricted_literature",))
    store = context.store
    goal = _goal(store, "Working goal")
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "A buildable paper",
            "authors": ["S. Smith"],
        }
    )
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Jones:2023xy",
            "title": "A restricted paper",
            "authors": ["J. Jones"],
        }
    )
    store.update_paper(
        {"inspire_texkey": "Jones:2023xy"}, set_build_policy="do_not_build"
    )

    project_file = file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")
    working_file = file_unit_id(
        FileAnchor(kind="working_dir", target=goal, revision=0, dir="code"),
        "solver.py",
    )
    note_file = file_unit_id(
        FileAnchor(kind="paper_dir", paper="texkey:Smith:2024ab"), "notes.md"
    )
    restricted_note = file_unit_id(
        FileAnchor(kind="paper_dir", paper="texkey:Jones:2023xy"), "notes.md"
    )

    assert contribution_closure(
        context, [UnitRef("research_file", project_file)]
    ) == (UnitRef("research_file", project_file),)
    assert contribution_closure(
        context, [UnitRef("research_file", working_file)]
    ) == (UnitRef("goal", goal),)
    assert contribution_closure(context, [UnitRef("research_file", note_file)]) == (
        UnitRef("literature_entry", "texkey:Smith:2024ab"),
    )
    assert contribution_closure(
        context, [UnitRef("restricted_literature_file", restricted_note)]
    ) == (UnitRef("restricted_literature_entry", "texkey:Jones:2023xy"),)
