"""Support answers against the rule read by brute force (sharing.md, § Keep-both, removals and support).

Each seed draws a small support graph — nodes the workspace deleted, some
requiring earlier ones, held by one to three incoming sides that may edit them,
and incoming dependents requiring some of them or an earlier dependent of their
own side — builds it as real projects, and plans a Pull of every side. It then
draws answer sets over every support choice the graph can raise, answers for
choices the plan does not offer among them, and resolves the plan under each.
Some graphs hold the shape where a unit an `include` brings is declined for
another requirement while a further `include` rests on it: M2 requiring M0 and
M1, a dependent requiring M2 and one requiring M0 and M1.

The oracle reads the graph, not the plan: it enumerates every reading of each
group of answers naming a common unit, keeps the consistent ones (each applies
exactly the answers whose need it grounds), and applies the rule as the
contract states it. It shares no code with `reconcile.py`.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from itertools import chain
from pathlib import Path

import pytest

from openphysics.sharing.reconcile import _plan
from openphysics.sharing.types import ComparisonStates, UnitRef

from sharing_lab import Lab, goal, node

pytestmark = pytest.mark.explicit_node_target

#: The seeds drawn; a failure names its seed and answer set.
SEEDS = tuple(range(36))

#: Answer sets drawn per graph.
ANSWER_SETS = 12

#: The most answers an answer set holds.
MOST_ANSWERS = 12

#: The five answers of the shape: M2 brought for D8 and declined for M0 beside
#: M1 included for it, and D9 including M0 and excluding M1.
SHAPE = {("D8", "M2"): "side", ("M2", "M1"): "side", ("M2", "M0"): "exclude",
         ("D9", "M0"): "side", ("D9", "M1"): "exclude"}


@dataclass(frozen=True)
class Graph:
    """A support graph: each deleted node's required nodes and the sides that
    edit it, the number of sides, each dependent's side and required units, and
    whether the graph holds the shape."""

    missing: dict[str, tuple[str, ...]]
    edits: dict[str, frozenset[int]]
    sides: int
    dependents: dict[str, tuple[int, tuple[str, ...]]]
    shaped: bool = False

    def requires(self, label: str) -> tuple[str, ...]:
        return self.missing[label] if label in self.missing else self.dependents[label][1]

    def pairs(self) -> list[tuple[str, str]]:
        """Every (requiring, required) pair a support choice can name."""
        return [
            (label, required)
            for label in chain(self.dependents, self.missing)
            for required in self.requires(label)
        ]


def _draw_graph(rng: random.Random) -> Graph:
    shaped = rng.random() < 0.4
    names = [f"M{index}" for index in range(rng.randint(3, 4) if shaped else rng.randint(2, 4))]
    missing = {
        name: tuple(sorted(rng.sample(names[:index], rng.randint(0, min(2, index)))))
        for index, name in enumerate(names)
    }
    if shaped:
        missing["M2"] = ("M0", "M1")
    sides = rng.randint(1, 3)
    edits = {
        name: frozenset(side for side in range(sides) if sides > 1 and rng.random() < 0.3)
        for name in names
    }
    dependents: dict[str, tuple[int, tuple[str, ...]]] = {}
    for index in range(rng.randint(1, 3)):
        side = rng.randrange(sides)
        pool = names + [label for label, (held, _) in dependents.items() if held == side]
        dependents[f"D{index}"] = (
            side, tuple(sorted(rng.sample(pool, rng.randint(1, min(2, len(pool)))))),
        )
    if shaped:
        dependents["D8"] = (rng.randrange(sides), ("M2",))
        dependents["D9"] = (rng.randrange(sides), ("M0", "M1"))
    return Graph(missing=missing, edits=edits, sides=sides, dependents=dependents, shaped=shaped)


def _draw_answer(rng: random.Random, graph: Graph, pair: tuple[str, str]) -> object:
    """`exclude`, or the side an `include` takes the unit from."""
    if rng.random() < 0.3:
        return "exclude"
    required = pair[1]
    return graph.dependents[required][0] if required in graph.dependents else rng.randrange(graph.sides)


def _draw_answers(rng: random.Random, graph: Graph) -> dict[tuple[str, str], object]:
    answers = {pair: _draw_answer(rng, graph, pair) for pair in graph.pairs() if rng.random() < 0.65}
    kept: set[tuple[str, str]] = set()
    if graph.shaped and rng.random() < 0.5:
        for pair, answer in SHAPE.items():
            answers[pair] = answer if answer == "exclude" else rng.randrange(graph.sides)
        kept = set(SHAPE)
    while len(answers) > MOST_ANSWERS:
        del answers[rng.choice(sorted(set(answers) - kept))]
    return answers


@dataclass
class Built:
    plan: object
    uids: dict[str, str]
    sides: list[str]


def _build(graph: Graph, root: Path) -> Built:
    lab = Lab(root)
    mine = lab.project("mine")
    h = goal(mine, "H")
    uids = {
        name: node(mine, name, f"{name} base", h, dependencies=list(required))
        for name, required in graph.missing.items()
    }
    common = lab.publish(mine)
    stores = [lab.clone(mine, f"s{side}") for side in range(graph.sides)]
    for name in reversed(list(graph.missing)):
        mine.delete_node(label=name, actor="human")
    for name, editors in graph.edits.items():
        for side in editors:
            node(
                stores[side], name, f"{name} from s{side}", h,
                dependencies=list(graph.missing[name]), update=True,
            )
    for name, (side, required) in graph.dependents.items():
        uids[name] = node(stores[side], name, f"{name} body", h, dependencies=list(required))
    checkpoints = [lab.publish(store) for store in stores]
    states = [lab.checkpoint(mine, checkpoint) for checkpoint in checkpoints]
    plan = plan_pull_all(lab, mine, states, checkpoints, common)
    return Built(plan=plan, uids=uids, sides=[state.label for state in states])


def plan_pull_all(lab, mine, states, checkpoints, common):
    from openphysics.sharing.reconcile import plan_pull

    return plan_pull(
        lab.workspace(mine), states,
        comparison=[ComparisonStates(checkpoint, (common,)) for checkpoint in checkpoints],
        states={common: lab.checkpoint(mine, common)},
    )


def _choice_id(built: Built, pair: tuple[str, str]) -> str:
    return f"support:node:{built.uids[pair[0]]}:node:{built.uids[pair[1]]}"


def _resolve(built: Built, graph: Graph, answers: dict, order: list) -> object:
    """The plan resolved under ``answers``, given in ``order``."""
    support: dict[str, tuple[str, UnitRef, UnitRef]] = {}
    given: dict[str, str] = {}
    for pair in order:
        answer = answers[pair]
        text = (
            answer if answer == "exclude"
            else "include" if graph.sides == 1 or pair[1] in graph.dependents
            else built.sides[answer]  # type: ignore[index]
        )
        choice_id = _choice_id(built, pair)
        given[choice_id] = text
        support[choice_id] = (
            text, UnitRef("node", built.uids[pair[0]]), UnitRef("node", built.uids[pair[1]])
        )
    basis = built.plan.basis  # type: ignore[attr-defined]
    return _plan(replace(basis, answers={**basis.answers, **given}, support=support))


# --- the oracle ----------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    applied: frozenset[tuple[str, str]]
    conflicts: frozenset[frozenset[tuple[str, str]]]
    written: tuple[tuple[str, int], ...]


def _oracle(graph: Graph, answers: dict[tuple[str, str], object]) -> Outcome:
    """The rule: each group's consistent readings; one without contradicting
    answers applies; otherwise the answers they differ on and the contradicting
    ones conflict, or the whole group where none is consistent, and the rest is
    decided again in the groups it forms. Conflicts are named in sets of
    conflicting answers naming a common unit."""
    applied: set[tuple[str, str]] = set()
    conflicting: set[tuple[str, str]] = set()
    queue = _groups(list(answers))
    while queue:
        group = queue.pop()
        readings = [
            reading for reading in _subsets(group)
            if _grounded(graph, answers, group, reading) == reading
        ]
        # Two consistent readings never give one result.
        assert len({_result(graph, answers, reading) for reading in readings}) == len(readings)
        contradicting: set[tuple[str, str]] = set()
        for reading in readings:
            contradicting |= _contradicting(answers, reading)
        if len(readings) == 1 and not contradicting:
            applied |= readings[0]
            continue
        if readings:
            found = (set().union(*readings) - set.intersection(*map(set, readings))) | contradicting
        else:
            found = set(group)
        conflicting |= found
        queue.extend(_groups([pair for pair in group if pair not in found]))
    written = _result(graph, answers, frozenset(applied))
    return Outcome(
        applied=frozenset(applied),
        conflicts=frozenset(frozenset(part) for part in _groups(sorted(conflicting))),
        written=tuple(sorted((name, min(sides)) for name, sides in written)),
    )


def _groups(pairs: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """The pairs in sets, two sharing a set when they name a common unit,
    directly or through others."""
    groups: list[set[tuple[str, str]]] = []
    for pair in pairs:
        joined = [group for group in groups if any(set(pair) & set(other) for other in group)]
        merged = {pair}.union(*joined)
        groups = [group for group in groups if group not in joined] + [merged]
    return [sorted(group) for group in groups]


def _subsets(group: list[tuple[str, str]]) -> list[frozenset[tuple[str, str]]]:
    return [
        frozenset(pair for index, pair in enumerate(group) if bits >> index & 1)
        for bits in range(2 ** len(group))
    ]


def _includes(answers, pair) -> bool:
    return answers[pair] != "exclude"


def _grounded(graph, answers, group, reading) -> frozenset[tuple[str, str]]:
    """The answers of ``group`` whose need ``reading`` grounds: reached from
    none, each resting only on units brought or declined by answers reached
    before it, whether a unit stays undeclined or is brought judged by the
    reading."""
    declined_by_reading = {pair[0] for pair in reading if not _includes(answers, pair)}
    brought_by_reading = {pair[1] for pair in reading if _includes(answers, pair)}
    reached: set[tuple[str, str]] = set()
    while True:
        brought = {pair[1] for pair in reached if _includes(answers, pair)}
        declined = {pair[0] for pair in reached if not _includes(answers, pair)}
        grown = set(reached)
        for requiring, required in group:
            # Written requiring it: a dependent is written without any answer,
            # a deleted node only once brought.
            requires = (requiring in graph.dependents or requiring in brought) and (
                required in graph.requires(requiring)
            )
            # Lacking apart from includes: a deleted node always, a dependent once declined.
            lacking = required in graph.missing or required in declined
            if _includes(answers, (requiring, required)):
                need = requires and requiring not in declined_by_reading and lacking
            else:
                need = requires and lacking and required not in brought_by_reading
            if need:
                grown.add((requiring, required))
        if grown == reached:
            return frozenset(reached)
        reached = grown


def _side(graph, answers, pair) -> int:
    required = pair[1]
    return graph.dependents[required][0] if required in graph.dependents else answers[pair]


def _result(graph, answers, reading) -> frozenset[tuple[str, frozenset[int]]]:
    """What a reading writes and the sides each written unit is taken from."""
    declined = {pair[0] for pair in reading if not _includes(answers, pair)}
    written: dict[str, set[int]] = {
        name: {side} for name, (side, _) in graph.dependents.items() if name not in declined
    }
    for pair in reading:
        if _includes(answers, pair) and pair[1] not in declined:
            written.setdefault(pair[1], set()).add(_side(graph, answers, pair))
    return frozenset((name, frozenset(sides)) for name, sides in written.items())


def _contradicting(answers, reading) -> set[tuple[str, str]]:
    """Includes taking one unit from different sides, and an include of a unit
    beside an exclude declining it."""
    found: set[tuple[str, str]] = set()
    for pair in reading:
        if not _includes(answers, pair):
            continue
        for other in reading:
            if other == pair:
                continue
            if _includes(answers, other) and other[1] == pair[1] and answers[other] != answers[pair]:
                found |= {pair, other}
            if not _includes(answers, other) and other[0] == pair[1]:
                found |= {pair, other}
    return found


# --- the plan, read the oracle's way --------------------------------------------


def _read(plan, built: Built, graph: Graph, answers: dict) -> Outcome:
    by_id = {_choice_id(built, pair): pair for pair in answers}
    applied = frozenset(
        pair for choice_id, pair in by_id.items()
        if choice_id in plan.choices and plan.choices[choice_id].selected is not None
    )
    conflicts = frozenset(frozenset(by_id[choice_id] for choice_id in group) for group in plan.conflicts)
    sources = plan.basis.resolution.write_source
    written = {}
    for label, uid_ in built.uids.items():
        if f"node:{uid_}" in plan.writes:
            written[label] = built.sides.index(sources[("node", uid_)])
    return Outcome(applied=applied, conflicts=conflicts, written=tuple(sorted(written.items())))


@pytest.mark.parametrize("seed", SEEDS)
def test_support_answers_follow_the_rule_as_the_contract_states_it(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    graph = _draw_graph(rng)
    built = _build(graph, tmp_path / "first")
    renamed = _build(graph, tmp_path / "renamed")
    for draw in range(ANSWER_SETS):
        answers = _draw_answers(rng, graph)
        if not answers:
            continue
        where = f"seed {seed}, answer set {draw}: {graph} {answers}"
        expected = _oracle(graph, answers)
        order = list(answers)
        plan = _resolve(built, graph, answers, order)
        assert _read(plan, built, graph, answers) == expected, where

        shuffled = order[:]
        rng.shuffle(shuffled)
        again = _resolve(built, graph, answers, shuffled)
        assert _read(again, built, graph, answers) == expected, f"{where} in order {shuffled}"
        assert again.conflicts == plan.conflicts and again.writes == plan.writes, where
        if draw < 3:
            assert _read(_resolve(renamed, graph, answers, order), renamed, graph, answers) == (
                expected
            ), f"{where} under renamed uids"

        resolution = plan.basis.resolution
        conflicted = {choice_id for group in plan.conflicts for choice_id in group}
        for pair in answers:
            choice_id = _choice_id(built, pair)
            if pair in expected.applied:
                assert resolution.needs(plan.basis.support[choice_id]), where
            else:
                assert choice_id in conflicted or choice_id not in plan.choices, where
