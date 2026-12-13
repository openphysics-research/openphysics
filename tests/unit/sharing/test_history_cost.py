"""What a Pull preview over a long keep-both history computes, and that it
computes it once.

Two collaborators share one origin and pull each other's newest checkpoint in
turn, keeping both copies of the file each edits (`conftest.py`'s
`twelve_rounds`). After twelve rounds the next puller has edited the file, and
one Pull preview is read: its held step (`operations._held`) asks `history.py`
how each side it aligns holds the members of the checkpoints the draft covers,
and those sides' answers share one reading of the history, which walks each of
its seeds once and computes each continuation once.
"""

from __future__ import annotations

from typing import Any

import pytest

from openphysics.sharing import history, operations


class HeldSteps:
    """Each call of `operations._held` while a test runs: `steps` holds, per
    call, what a spy saw during it, and `seen` is that call's list while one
    is under way."""

    def __init__(self) -> None:
        self.steps: list[list[Any]] = []
        self._under_way: list[list[Any]] = []

    @property
    def seen(self) -> list[Any] | None:
        return self._under_way[-1] if self._under_way else None


@pytest.fixture()
def held_steps(monkeypatch: pytest.MonkeyPatch) -> HeldSteps:
    spied = HeldSteps()
    real = operations._held

    def held(*args: Any, **kwargs: Any) -> Any:
        step: list[Any] = []
        spied.steps.append(step)
        spied._under_way.append(step)
        try:
            return real(*args, **kwargs)
        finally:
            spied._under_way.pop()

    monkeypatch.setattr(operations, "_held", held)
    return spied


def test_the_held_step_walks_each_seed_once_over_one_reading(
    twelve_rounds: Any, held_steps: HeldSteps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every walk of the history the held step makes is over one `_History`,
    and no seeds are walked twice under the same set-aside."""
    real = history._propagate_walk

    def walk(reading: Any, seeds: Any, *, set_aside: frozenset[str] = frozenset()) -> Any:
        if held_steps.seen is not None:
            held_steps.seen.append((reading, (tuple(seeds.items()), set_aside)))
        return real(reading, seeds, set_aside=set_aside)

    monkeypatch.setattr(history, "_propagate_walk", walk)
    assert twelve_rounds.preview().plan is not None

    assert held_steps.steps and all(held_steps.steps)
    for step in held_steps.steps:
        readings = {id(reading) for reading, _ in step}
        keys = [key for _, key in step]
        assert len(readings) == 1, f"{len(step)} walks over {len(readings)} readings"
        assert len(keys) == len(set(keys)), f"{len(keys) - len(set(keys))} walks repeat one"


def test_the_held_step_computes_each_continuation_once(
    twelve_rounds: Any, held_steps: HeldSteps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No continuation of a member is computed twice across the checkpoints
    the held step answers for: a computation is counted where its key is not
    yet kept."""
    real = history._Continuations.of

    def of(self: Any, checkpoint: str, family: str, member: str, unit: Any) -> Any:
        if held_steps.seen is not None and (checkpoint, family, member, unit) not in self._of:
            held_steps.seen.append((checkpoint, family, member, unit))
        return real(self, checkpoint, family, member, unit)

    monkeypatch.setattr(history._Continuations, "of", of)
    assert twelve_rounds.preview().plan is not None

    assert held_steps.steps and all(held_steps.steps)
    for step in held_steps.steps:
        assert len(step) == len(set(step)), f"{len(step)} computations of {len(set(step))} continuations"
