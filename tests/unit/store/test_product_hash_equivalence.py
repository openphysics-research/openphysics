"""Within one workspace, a node's hash moves exactly when an id-keyed hash would.

A node's hash takes each dependency by ``uid``, the identity a node keeps in
every workspace. Within one workspace a node's ``uid`` and its ``node_id`` are
both fixed for the node's lifetime and determine each other, so the dependency
set by uid moves exactly when the same set by id moves, and every derivation
that compares hashes — APPROVED and the judge path's refusal of a stale read —
answers as it would over ids. Stage content dirtiness follows edit events and
is checked independently of hash equivalence.

This drives a small graph through the transitions the hash exists to detect and
the ones it must ignore. After each, every node's unchained and judged hash has
moved if and only if the same formula keyed by ``node_id``, computed beside it
over the same rows, has moved.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from openphysics.common import stable_hash
from openphysics.errors import ValidationError
from openphysics.store import ensure_project
from openphysics.store.product_judgments import (
    Product,
    node_judged_hash,
    node_unchained_hash,
)


CRITIC = "calculator-critic"
THRESHOLD = "MINOR"
SUBJECT = "draft:SUBJECT"
STAGE = "draft:STAGE"
WALD = "Wald1984:wald.pdf:446:D.9"
WALD_NEXT = "Wald1984:wald.pdf:447:D.10"
WEINBERG = "Weinberg1995:qft.pdf:12:3.1"
STABLE_FIELDS = {
    "description": "the stable premise",
    "content": "P = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


# --- The id-keyed formula ---------------------------------------------------
#
# The node hash with each dependency entered by its ``node_id``: sorted ids in
# ``dependencies``, and ``[node_id, unchained hash]`` pairs in
# ``dependency_hashes``. It reads the same rows the store's hashers read.


def _by_id_dependencies(conn: sqlite3.Connection, node_id: int) -> list[int]:
    return [
        int(row[0])
        for row in conn.execute(
            "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
            (node_id,),
        )
    ]


def _by_id_fields(conn: sqlite3.Connection, node_id: int) -> dict | None:
    row = conn.execute(
        "SELECT content, description, paper_references FROM nodes WHERE node_id = ?",
        (node_id,),
    ).fetchone()
    if row is None:
        return None
    references = json.loads(row["paper_references"] or "[]")
    return {
        "content": row["content"] or "",
        "description": row["description"] or "",
        "dependencies": sorted(_by_id_dependencies(conn, node_id)),
        "paper_references": [str(reference) for reference in references],
    }


def _by_id_unchained(conn: sqlite3.Connection, node_id: int) -> str | None:
    fields = _by_id_fields(conn, node_id)
    return None if fields is None else stable_hash(fields)


def _by_id_judged(conn: sqlite3.Connection, node_id: int) -> str | None:
    fields = _by_id_fields(conn, node_id)
    if fields is None:
        return None
    pairs = []
    for dependency_id in fields["dependencies"]:
        digest = _by_id_unchained(conn, dependency_id)
        if digest is not None:
            pairs.append([dependency_id, digest])
    return stable_hash({**fields, "dependency_hashes": sorted(pairs)})


# --- Snapshots ---------------------------------------------------------------


@dataclass(frozen=True)
class _Hashes:
    label: str
    by_uid: tuple[str | None, str | None]
    by_id: tuple[str | None, str | None]


def _snapshot(store) -> dict[int, _Hashes]:
    with store._connect() as conn:
        return {
            int(row["node_id"]): _Hashes(
                label=row["label"],
                by_uid=(
                    node_unchained_hash(conn, int(row["node_id"])),
                    node_judged_hash(conn, int(row["node_id"])),
                ),
                by_id=(
                    _by_id_unchained(conn, int(row["node_id"])),
                    _by_id_judged(conn, int(row["node_id"])),
                ),
            )
            for row in conn.execute("SELECT node_id, label FROM nodes")
        }


def _disagreements(
    before: dict[int, _Hashes], after: dict[int, _Hashes]
) -> list[str]:
    """Every node present on both sides whose hash moved under one keying and
    not the other."""
    found = []
    for node_id in sorted(before.keys() & after.keys()):
        for index, kind in enumerate(("unchained", "judged")):
            by_uid = before[node_id].by_uid[index] != after[node_id].by_uid[index]
            by_id = before[node_id].by_id[index] != after[node_id].by_id[index]
            if by_uid != by_id:
                found.append(
                    f"{after[node_id].label} {kind}: moved by uid {by_uid}, "
                    f"by id {by_id}"
                )
    return found


def _moved_by_id(
    before: dict[int, _Hashes], after: dict[int, _Hashes], node_id: int
) -> tuple[bool, bool]:
    return (
        before[node_id].by_id[0] != after[node_id].by_id[0],
        before[node_id].by_id[1] != after[node_id].by_id[1],
    )


# --- The graph ---------------------------------------------------------------


@dataclass
class _Graph:
    """``draft:SUBJECT`` depends on ``draft:DEP`` (which depends on
    ``draft:GRAND``) and on the stable ``STABLE_DEP``; ``draft:EXTRA`` stands
    by to be added. The resolved Stage ``draft:STAGE`` curated into the stable
    ``PRODUCT``, which depends on ``STABLE_DEP`` too."""

    store: object
    target: dict
    stable: str = "STABLE_DEP"
    product: str = "PRODUCT"
    #: The id-keyed unchained hash of ``PRODUCT`` when the Stage resolved: the
    #: counterpart of the ``resolved_hash`` the resolution stamped.
    stamped: str | None = None
    subject: dict = field(
        default_factory=lambda: {
            "content": "I(s) at one loop",
            "description": "the s-channel loop integral",
            "prenode_dependencies": ["draft:DEP"],
            "paper_references": [WALD, WEINBERG],
        }
    )

    @classmethod
    def build(cls, project_root: Path) -> "_Graph":
        store = ensure_project(project_root)
        config = store.load_config()
        config.setdefault("workflow", {})["labels_locked"] = False
        store.save_config(config)
        target = store.target_create(label="Equivalence fixture")
        graph = cls(store=store, target=target)
        store.store_node(label=graph.stable, actor="human", **STABLE_FIELDS)
        graph.emit("grand", content="G at LO")
        graph.emit("dep", content="D from G", dependencies=["draft:GRAND"])
        graph.emit("extra", content="E, standing by")
        graph.revise_subject()

        stage_target = store.target_create(label="Stage fixture")
        store.store_prenode(
            label_stem="stage",
            description="the Stage narrative",
            content="the product, as the Stage tells it",
            target=stage_target["id"],
            revision=stage_target["revision"],
            role_set="calculator",
        )
        store.store_node(
            label=graph.product,
            draft_handle=STAGE,
            actor="human",
            override_review=True,
            dependencies=[graph.stable],
            **STABLE_FIELDS,
        )
        store.mark_draft_resolved(
            draft_handle=STAGE, resolution_state="resolved", note="curated"
        )
        assert store.stage_staleness()[STAGE]["stale"] is False
        with store._connect() as conn:
            graph.stamped = _by_id_unchained(conn, graph.node_id(graph.product))
        return graph

    # Writes, each through the store's own write path.

    def emit(self, stem: str, *, content: str, dependencies=(), **fields) -> None:
        """Mint or re-emit a prenode of the fixture's loop (``store_prenode``)."""
        self.store.store_prenode(
            label_stem=stem,
            description=fields.pop("description", f"{stem} claim"),
            content=content,
            dependencies=list(dependencies),
            target=self.target["id"],
            revision=self.target["revision"],
            role_set="calculator",
            **fields,
        )

    def revise_subject(self, *, declare_stable: bool = True, **changes) -> None:
        self.subject.update(changes)
        dependencies = list(self.subject["prenode_dependencies"])
        if declare_stable:
            dependencies.append(self.stable)
        self.emit(
            "subject",
            content=self.subject["content"],
            description=self.subject["description"],
            dependencies=dependencies,
            paper_references=list(self.subject["paper_references"]),
        )

    def verify(self, label: str) -> None:
        self.store.judge_node(
            label=label, verdict="NOISSUE", feedback="checked", actor="human"
        )
        assert self.status(label) == "verified"

    def rename(self, attribute: str, new_label: str) -> None:
        self.store.rename_node(label=getattr(self, attribute), new_label=new_label)
        setattr(self, attribute, new_label)

    def delete_recreate_redeclare(self) -> list[Callable[[], None]]:
        """The stable dependency deleted (a repair delete rewrites both
        dependents' edges), recreated under the same label with the same
        content, and declared again by both dependents."""
        return [
            lambda: self.store.delete_node(
                label=self.stable, actor="human", repair=True
            ),
            lambda: self.store.store_node(
                label=self.stable, actor="human", **STABLE_FIELDS
            ),
            lambda: self.revise_subject(),
            lambda: self.store.store_node(
                label=self.product,
                dependencies=[self.stable],
                actor="human",
                may_update=True,
            ),
        ]

    # Reads.

    def node_id(self, label: str) -> int:
        with self.store._connect() as conn:
            return int(
                conn.execute(
                    "SELECT node_id FROM nodes WHERE label = ?", (label,)
                ).fetchone()["node_id"]
            )

    def status(self, label: str) -> str:
        with self.store._connect() as conn:
            return conn.execute(
                "SELECT status FROM nodes WHERE label = ?", (label,)
            ).fetchone()["status"]

    def judge(self, *, hash: str, round: int) -> None:
        self.store.judge_product(
            product_kind="prenode",
            product_ref=SUBJECT,
            hash=hash,
            critic_role_set=CRITIC,
            verdict="NOISSUE",
            feedback="reviewed",
            round=round,
            target_id=self.target["id"],
            revision=self.target["revision"],
        )

    def judge_and_close(self, *, hash: str, round: int) -> None:
        self.judge(hash=hash, round=round)
        report = self.store.upsert_communication(
            kind="report",
            role_set=CRITIC,
            target_id=self.target["id"],
            revision=self.target["revision"],
            round=round,
            payload={"summary": f"round {round} closed"},
        )
        self.store.close_round_judgments(
            critic_role_set=CRITIC,
            round=round,
            target_id=self.target["id"],
            revision=self.target["revision"],
            report_id=report["id"],
        )

    def approved(self) -> bool:
        return self.store.is_critic_approved(
            product=Product.prenode(node_id=self.node_id(SUBJECT)),
            critic_role_set=CRITIC,
            verdict_threshold=THRESHOLD,
        )

    def verdict_lands(self, *, hash: str, round: int) -> bool:
        try:
            self.judge(hash=hash, round=round)
        except ValidationError as error:
            assert "changed after you read it" in str(error)
            return False
        return True


# --- The transitions ---------------------------------------------------------


#: A stable node for ``STABLE_DEP`` to depend on: the second level below
#: ``draft:SUBJECT`` on its stable side.
BASE_FIELDS = {**STABLE_FIELDS, "description": "the base", "content": "B = 0"}


def _stable_dependency_gains_a_dependency(g: "_Graph") -> list[Callable[[], None]]:
    return [
        lambda: g.store.store_node(label="BASE", actor="human", **BASE_FIELDS),
        lambda: g.store.store_node(
            label=g.stable, dependencies=["BASE"], actor="human", may_update=True
        ),
    ]


def _second_level_deleted_and_recreated(g: "_Graph") -> list[Callable[[], None]]:
    """``BASE``, below ``STABLE_DEP``, deleted by a repair delete, recreated
    under the same label with the same content, and declared again."""
    return [
        lambda: g.store.delete_node(label="BASE", actor="human", repair=True),
        lambda: g.store.store_node(label="BASE", actor="human", **BASE_FIELDS),
        lambda: g.store.store_node(
            label=g.stable, dependencies=["BASE"], actor="human", may_update=True
        ),
    ]



@dataclass(frozen=True)
class _Transition:
    name: str
    steps: Callable[[_Graph], list[Callable[[], None]]]
    #: Whether the id-keyed unchained and judged hash of ``draft:SUBJECT``
    #: move across the whole transition — what makes each case discriminating.
    subject_moves: tuple[bool, bool]
    #: Whether the Stage reads stale afterwards.
    stage_moves: bool = False
    #: Whether the product's unchained hash changes across the transition.
    product_hash_moves: bool = False
    setup: Callable[[_Graph], None] = lambda graph: None


TRANSITIONS = [
    _Transition(
        "a same-target re-emission",
        lambda g: [lambda: g.revise_subject()],
        (False, False),
    ),
    _Transition(
        "a dependency verified",
        lambda g: [lambda: g.verify(g.stable)],
        (False, False),
    ),
    _Transition(
        "a dependency locked",
        lambda g: [lambda: g.store.lock_node(label=g.stable)],
        (False, False),
        setup=lambda g: g.verify(g.stable),
    ),
    _Transition(
        "a dependency unlocked",
        lambda g: [lambda: g.store.unlock_node(label=g.stable)],
        (False, False),
        setup=lambda g: (g.verify(g.stable), g.store.lock_node(label=g.stable)),
    ),
    _Transition(
        "the Stage's product verified",
        lambda g: [lambda: g.verify(g.product)],
        (False, False),
        setup=lambda g: g.verify(g.stable),
    ),
    _Transition(
        "a dependency flagged",
        lambda g: [
            lambda: g.store.flag_node(label=g.stable, reason="suspect", actor="human")
        ],
        (False, False),
    ),
    _Transition(
        "a dependency unflagged",
        lambda g: [
            lambda: g.store.flag_node(label=g.stable, flagged=False, actor="human")
        ],
        (False, False),
        setup=lambda g: g.store.flag_node(
            label=g.stable, reason="suspect", actor="human"
        ),
    ),
    _Transition(
        "a dependency's label renamed",
        lambda g: [lambda: g.rename("stable", "STABLE_DEP_RENAMED")],
        (False, False),
    ),
    _Transition(
        "the Stage's product renamed",
        lambda g: [lambda: g.rename("product", "PRODUCT_RENAMED")],
        (False, False),
    ),
    _Transition(
        "the Stage's product content edited",
        lambda g: [lambda: g.store.store_node(
            label=g.product, content="P = 2", actor="human", may_update=True
        )],
        (False, False),
        stage_moves=True,
        product_hash_moves=True,
    ),
    _Transition(
        "the Stage's product description edited",
        lambda g: [lambda: g.store.store_node(
            label=g.product, description="reworded product", actor="human", may_update=True
        )],
        (False, False),
        product_hash_moves=True,
    ),
    _Transition(
        "the Stage's product content edited and reverted",
        lambda g: [lambda content=content: g.store.store_node(
            label=g.product, content=content, actor="human", may_update=True
        ) for content in ("P = 2", STABLE_FIELDS["content"])],
        (False, False),
        stage_moves=True,
    ),
    _Transition(
        "a content edit",
        lambda g: [lambda: g.revise_subject(content="I(s) corrected at one loop")],
        (True, True),
    ),
    _Transition(
        "a description edit",
        lambda g: [lambda: g.revise_subject(description="a reworded summary")],
        (True, True),
    ),
    _Transition(
        "a paper-reference edit",
        lambda g: [
            lambda: g.revise_subject(
                paper_references=[WALD_NEXT, WEINBERG]
            )
        ],
        (True, True),
    ),
    _Transition(
        "a paper-reference reorder",
        lambda g: [
            lambda: g.revise_subject(
                paper_references=[WEINBERG, WALD]
            )
        ],
        (True, True),
    ),
    _Transition(
        "a dependency added",
        lambda g: [
            lambda: g.revise_subject(prenode_dependencies=["draft:DEP", "draft:EXTRA"])
        ],
        (True, True),
    ),
    _Transition(
        "a dependency removed",
        lambda g: [lambda: g.revise_subject(declare_stable=False)],
        (True, True),
    ),
    _Transition(
        "a prenode dependency's own content edited",
        lambda g: [
            lambda: g.emit(
                "dep", content="D from G, corrected", dependencies=["draft:GRAND"]
            )
        ],
        (False, True),
    ),
    _Transition(
        "a stable dependency's own content edited",
        lambda g: [
            lambda: g.store.store_node(
                label=g.stable, content="P = 2", actor="human", may_update=True
            )
        ],
        (False, True),
    ),
    _Transition(
        "a dependency's own dependency edited",
        lambda g: [lambda: g.emit("grand", content="G at NLO")],
        (False, False),
    ),
    _Transition(
        "a dependency deleted and recreated under the same label",
        lambda g: g.delete_recreate_redeclare(),
        (True, True),
        product_hash_moves=True,
    ),
    # One level down, where a dependency's own dependencies enter its
    # unchained hash by uid.
    _Transition(
        "a prenode dependency's own dependency set grows",
        lambda g: [
            lambda: g.emit(
                "dep", content="D from G", dependencies=["draft:GRAND", "draft:EXTRA"]
            )
        ],
        (False, True),
    ),
    _Transition(
        "a stable dependency gains a dependency",
        _stable_dependency_gains_a_dependency,
        (False, True),
    ),
    _Transition(
        "a dependency's dependency deleted and recreated under the same label",
        _second_level_deleted_and_recreated,
        (False, True),
        setup=lambda g: [step() for step in _stable_dependency_gains_a_dependency(g)],
    ),
]


@pytest.mark.parametrize("transition", TRANSITIONS, ids=lambda t: t.name)
def test_the_hash_moves_exactly_when_the_id_keyed_hash_moves(
    project_root: Path, transition: _Transition
) -> None:
    graph = _Graph.build(project_root)
    transition.setup(graph)
    served = graph.store.prenode_live_hash(SUBJECT)
    graph.judge_and_close(hash=served, round=1)
    assert graph.approved()

    start = before = _snapshot(graph.store)
    for step in transition.steps(graph):
        step()
        after = _snapshot(graph.store)
        assert _disagreements(before, after) == []
        before = after
    assert _disagreements(start, after) == []

    subject_id = graph.node_id(SUBJECT)
    moved = _moved_by_id(start, after, subject_id)
    assert moved == transition.subject_moves

    # The derivations that compare hashes answer as they would over ids: the
    # standing verdict counts, and a verdict cast at the served read lands,
    # exactly while the id-keyed judged hash stands still.
    assert graph.approved() is (not moved[1])
    assert graph.verdict_lands(hash=served, round=2) is (not moved[1])

    with graph.store._connect() as conn:
        product_now = _by_id_unchained(conn, graph.node_id(graph.product))
    assert (product_now != graph.stamped) is transition.product_hash_moves
    stale = graph.store.stage_staleness()[STAGE]["stale"]
    assert stale is transition.stage_moves
