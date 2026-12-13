"""``DerivationManager`` recomputes an artifact when a declared input moves.

The first reconcile primes the baseline without recomputing (startup/init
already produced the artifact); afterwards an artifact recomputes iff one of its
declared inputs changed, and its recompute receives the changed input keys.
"""

from __future__ import annotations

from openphysics.derivation import Derivation, DerivationManager


def _manager(record: list[tuple[str, ...]]) -> DerivationManager:
    return DerivationManager(
        (
            Derivation(
                name="bundle",
                inputs=("skills", "settings"),
                recompute=lambda changed: record.append(changed),
            ),
        )
    )


def test_first_reconcile_primes_without_recompute() -> None:
    record: list[tuple[str, ...]] = []
    manager = _manager(record)

    assert manager.reconcile({"skills": 1, "settings": 1}) == []
    assert record == []


def test_recomputes_when_a_declared_input_changes() -> None:
    record: list[tuple[str, ...]] = []
    manager = _manager(record)
    manager.reconcile({"skills": 1, "settings": 1})

    assert manager.reconcile({"skills": 1, "settings": 2}) == ["bundle"]
    assert record == [("settings",)]


def test_no_recompute_when_inputs_unchanged() -> None:
    record: list[tuple[str, ...]] = []
    manager = _manager(record)
    manager.reconcile({"skills": 1, "settings": 1})

    assert manager.reconcile({"skills": 1, "settings": 1}) == []
    assert record == []


def test_recompute_receives_every_changed_input() -> None:
    record: list[tuple[str, ...]] = []
    manager = _manager(record)
    manager.reconcile({"skills": 1, "settings": 1})

    manager.reconcile({"skills": 2, "settings": 2})
    assert record == [("skills", "settings")]


def test_each_change_reacts_once() -> None:
    record: list[tuple[str, ...]] = []
    manager = _manager(record)
    manager.reconcile({"skills": 1, "settings": 1})
    manager.reconcile({"skills": 1, "settings": 2})

    # Same revisions again: the baseline advanced, so no second recompute.
    assert manager.reconcile({"skills": 1, "settings": 2}) == []
    assert record == [("settings",)]


def test_concurrent_reconcile_recomputes_once() -> None:
    import threading
    import time

    record: list[tuple[str, ...]] = []

    def _slow_recompute(changed: tuple[str, ...]) -> None:
        # Widen the in-lock critical section so that, WITHOUT the lock, a second
        # concurrent reconcile also passes the change check and recomputes before
        # ``_seen`` is updated. With the lock this still collapses to one recompute.
        time.sleep(0.05)
        record.append(changed)

    manager = DerivationManager(
        (
            Derivation(
                name="bundle",
                inputs=("settings",),
                recompute=_slow_recompute,
            ),
        )
    )
    manager.reconcile({"settings": 1})  # prime

    # All threads observe the same change at once; the lock must collapse them
    # to a single recompute (not one per concurrent reconcile).
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        manager.reconcile({"settings": 2})

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert record == [("settings",)]


