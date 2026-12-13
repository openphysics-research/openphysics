"""Declared derivation-dependency manager.

Derived artifacts (today: the composed skill bundle) are recomputed when any of
their declared inputs changes, rather than by recompose calls hand-wired at each
mutation site. A :class:`Derivation` names its input-revision keys and a
recompute action; :class:`DerivationManager` recomputes an artifact whenever one
of its inputs' revisions differs from the last reconciled value.

The daemon SSE loop already computes a revision per input every tick and passes
them to :meth:`DerivationManager.reconcile`, which recomputes exactly the
artifacts whose inputs moved. Adding a derived artifact means declaring its
inputs here, not editing every site that mutates an input.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class Derivation:
    """A derived artifact and the input-revision keys it depends on.

    ``recompute`` receives the tuple of input keys that changed, so it can label
    the recompute with the reason that triggered it.
    """

    name: str
    inputs: tuple[str, ...]
    recompute: Callable[[tuple[str, ...]], Any]


class DerivationManager:
    """Recompute derived artifacts when any declared input revision changes.

    Holds the last reconciled revision per input. The first reconcile primes the
    baseline without recomputing — startup/init already produced the artifacts;
    subsequent reconciles recompute an artifact iff one of its inputs moved.

    Reconciliation is serialized by a lock: a backend's manager is shared across
    every open SSE stream and invoked off-thread, so the lock guarantees a change
    is recomputed once (not once per stream) and that recomputes never overlap.
    """

    def __init__(self, derivations: tuple[Derivation, ...]) -> None:
        self._derivations = tuple(derivations)
        self._seen: dict[str, Any] = {}
        self._primed = False
        self._lock = threading.Lock()

    def reconcile(self, revisions: Mapping[str, Any]) -> list[str]:
        """Recompute each artifact whose inputs moved; return their names."""
        with self._lock:
            if not self._primed:
                self._seen = dict(revisions)
                self._primed = True
                return []
            recomputed: list[str] = []
            for derivation in self._derivations:
                changed = tuple(
                    key
                    for key in derivation.inputs
                    if revisions.get(key) != self._seen.get(key)
                )
                if changed:
                    derivation.recompute(changed)
                    recomputed.append(derivation.name)
            self._seen.update(revisions)
            return recomputed

