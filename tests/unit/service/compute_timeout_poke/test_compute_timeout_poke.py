"""A compute timeout reaches the thread that can raise the ceiling.

The failure text goes to the dispatched subagent that hit it, which has no
user-facing channel and cannot raise `capabilities.<id>.timeout_seconds` itself
— the leaf bounds a computation, so an agent's write to it stages for the user.
The capability records the timeout; `pokes.compute_timeout` is how the main
thread learns of it.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.store import ensure_project


def _pokes(backend: BackendService) -> dict:
    status = backend.get_workflow_status()
    return status["subscriptions"]["pokes"]["data"]["pokes"]


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    return BackendService(project_root)


def test_no_timeouts_no_poke(project_root: Path) -> None:
    assert "compute_timeout" not in _pokes(_backend(project_root))


def test_one_timeout_raises_the_poke_with_its_count_and_threshold(
    project_root: Path,
) -> None:
    """Threshold 1: the run this issue records abandoned the capability on its
    first timeout, so one is already the whole signal."""
    backend = _backend(project_root)
    backend.store.record_compute_timeout("mathematica")

    poke = _pokes(backend)["compute_timeout"]

    assert poke["suggested"] is True
    assert poke["count"] == 1
    assert poke["threshold"] == 1
    assert poke["capability_id"] == "mathematica"
    assert poke["timeout_seconds"] == (
        backend.get_settings()["capabilities"]["mathematica"]["timeout_seconds"]
    )
    assert poke["reason"] == (
        f"1 compute call(s) on Mathematica timed out at "
        f"{poke['timeout_seconds']} s since the timeout was last set; raising "
        "`capabilities.mathematica.timeout_seconds` is the user's call — "
        "surface it."
    )


def test_the_count_is_the_unacknowledged_timeouts(project_root: Path) -> None:
    backend = _backend(project_root)
    for _ in range(3):
        backend.store.record_compute_timeout("mathematica")

    assert _pokes(backend)["compute_timeout"]["count"] == 3


def test_writing_the_timeout_clears_the_poke(project_root: Path) -> None:
    """The write is the acknowledgement: the user has answered the condition,
    and only a timeout after it is news again."""
    backend = _backend(project_root)
    backend.store.record_compute_timeout("mathematica")
    assert "compute_timeout" in _pokes(backend)

    backend.patch_config_setting(
        path="capabilities.mathematica.timeout_seconds", value=600, actor="human"
    )

    assert "compute_timeout" not in _pokes(backend)

    # An explicit later stamp: `utc_now` is second-resolution, and a timeout in
    # the same second as the write is one the write already answers — a call
    # cannot time out and be recorded inside the second its ceiling was raised.
    backend.store.record_compute_timeout("mathematica", at="2099-01-01T00:00:00Z")
    raised = _pokes(backend)["compute_timeout"]
    assert raised["count"] == 1
    assert raised["timeout_seconds"] == 600


def test_a_capability_with_no_bound_raises_nothing(project_root: Path) -> None:
    """A null `timeout_seconds` removes the bound, so the poke would name a
    decision the user cannot take."""
    backend = _backend(project_root)
    backend.patch_config_setting(
        path="capabilities.mathematica.timeout_seconds", value=None, actor="human"
    )
    backend.store.record_compute_timeout("mathematica")

    assert "compute_timeout" not in _pokes(backend)


def test_the_record_keeps_a_bounded_window(project_root: Path) -> None:
    """A runaway loop must not grow the row without bound."""
    backend = _backend(project_root)
    for _ in range(25):
        backend.store.record_compute_timeout("maple")

    assert len(backend.store.get_compute_timeouts("maple")) == 20
