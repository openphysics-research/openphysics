"""``BackendService.request_compose`` is the single-flight seam every
autonomous compose passes through. It must demand a pass only when the project
is initialized, honor the suppression flag, skip a pass whose inputs already
match the persisted manifest, and record a failure rather than raising it into
an otherwise-successful caller.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.service import BackendService


def test_runs_only_when_initialized(project_root: Path, monkeypatch) -> None:
    service = BackendService(project_root)
    calls: list[str] = []
    monkeypatch.setattr(
        service,
        "compose_skills",
        lambda: (calls.append("ran"), {"ok": True, "diagnostics": []})[1],
    )

    # Uninitialized project: the seam suppresses the demand and never
    # calls ``compose_skills``.
    assert service.request_compose(trigger="test").status == "suppressed"
    assert calls == []

    service.initialize_project()
    assert service.request_compose(trigger="test").composed is True
    assert calls == ["ran"]


def test_pending_first_setup_explains_suppressed_compose(project_root: Path) -> None:
    service = BackendService(project_root)
    service.store.ensure_project()
    service.paths.write_initialization_phase("stages")

    assert service.request_compose(trigger="startup").status == "suppressed"
    assert any(
        "Finish Setup" in check.message and "openphysics init" in check.message
        for check in service._skills_readiness_checks({})
    )
    assert any(
        record.get("event") == "skill_auto_compose_suppressed"
        and record["context"].get("reason") == "initialization_pending"
        for record in read_log_records(service.paths)
    )


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_unreadable_marker_is_logged_and_ignored(project_root: Path, kind: str) -> None:
    service = BackendService(project_root)
    service.store.ensure_project()
    marker = service.paths.initialization_pending_path
    if kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("requires a platform with named pipes")
        os.mkfifo(marker)
    else:
        marker.mkdir()

    assert service.first_initialization_phase() is None
    assert service.first_initialization_phase() is None
    assert sum(
        record.get("event") == "initialization_marker_unreadable"
        for record in read_log_records(service.paths)
    ) == 1


def test_an_overlong_marker_cannot_match_a_phase_by_prefix(project_root: Path) -> None:
    service = BackendService(project_root)
    service.store.ensure_project()
    service.paths.initialization_pending_path.write_bytes(b"stages" + b" " * 20 + b"other")

    assert service.first_initialization_phase() is None


def test_records_compose_failures_rather_than_raising(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    def boom() -> dict:
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "compose_skills", boom)
    outcome = service.request_compose(trigger="test")
    assert outcome.failed is True
    assert isinstance(outcome.error, RuntimeError)


def test_unchanged_inputs_skip_the_recompose(project_root: Path) -> None:
    """``stale_check_hash`` is the digest of the composition's inputs, so an
    equal freshly computed hash means the recompose can only re-stamp the row
    already on disk. The automatic triggers skip it; the loop in
    ``recompose-loop-stale-manifest-hash`` was 36 such rows in a day.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    before = service.list_skill_manifests(limit=50)
    assert len(before) == 1

    assert service.request_compose(trigger="derivation:settings").status == "unchanged"
    assert service.list_skill_manifests(limit=50) == before

    # An input that did move still recomposes.
    config = service.get_settings()
    config["staff"][0]["effort"] = "high"
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")

    assert service.request_compose(trigger="derivation:settings").composed is True
    assert len(service.list_skill_manifests(limit=50)) == 2


def test_external_drift_repair_bypasses_unchanged_input_skip(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    calls: list[str] = []
    monkeypatch.setattr(
        service,
        "compose_skills",
        lambda: (calls.append("repaired"), {"ok": True, "diagnostics": []})[1],
    )

    assert service.request_compose(trigger="startup").status == "unchanged"
    assert calls == []

    assert service.request_compose(
        trigger="startup", _repair_external_drift=True
    ).composed is True
    assert calls == ["repaired"]


def test_the_suppression_flag_stops_every_autonomous_trigger(
    project_root: Path, monkeypatch
) -> None:
    """``openphysics upgrade`` runs its daemon under
    ``OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE``: for that process's lifetime its
    own drift-checked regeneration is the authority, and a compose the daemon
    starts on its own initiative would either heal the user's edit before the
    endpoint can report it or land on the tree a blocked run just restored.

    Every autonomous initiator — startup, the readiness-stale heal, install
    completion, the post-write derivation recompute — arrives through this one
    method, so gating it here is what makes the suppression complete. The
    refusal is logged with the trigger that asked, so the reason a bundle stayed
    stale is on the record.
    """

    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")
    service = BackendService(project_root)
    service.initialize_project()

    calls: list[str] = []
    monkeypatch.setattr(
        service,
        "compose_skills",
        lambda: (calls.append("ran"), {"ok": True, "diagnostics": []})[1],
    )

    triggers = ("startup", "init", "readiness_stale_manifest", "derivation:settings")
    for trigger in triggers:
        assert service.request_compose(trigger=trigger).status == "suppressed"
    assert calls == []

    suppressed = [
        record["context"]["trigger"]
        for record in read_log_records(service.paths)
        if record["event"] == "skill_auto_compose_suppressed"
    ]
    assert suppressed == list(triggers)


def test_without_the_flag_the_same_triggers_compose(
    project_root: Path, monkeypatch
) -> None:
    """The control: the gate is the flag, not the trigger name."""
    monkeypatch.delenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", raising=False)
    service = BackendService(project_root)
    service.initialize_project()

    calls: list[str] = []
    monkeypatch.setattr(
        service,
        "compose_skills",
        lambda: (calls.append("ran"), {"ok": True, "diagnostics": []})[1],
    )
    assert (
        service.request_compose(
            trigger="readiness_stale_manifest", _repair_external_drift=True
        ).composed
        is True
    )
    assert calls == ["ran"]


def test_a_compose_lock_timeout_is_not_remembered_as_a_verdict(
    project_root: Path, monkeypatch
) -> None:
    """The seam refuses to retry a hash whose pass failed until the inputs
    move. A `ComposeLockTimeout` is not a verdict on those inputs — another
    process held the project's compose lock and nothing was attempted — so
    remembering it would leave the project un-composable until something else
    moved the hash.
    """
    from openphysics.errors import ComposeLockTimeout

    service = BackendService(project_root)
    service.initialize_project()
    attempts: list[str] = []
    outcomes: list[Exception] = [ComposeLockTimeout("another process is composing")]

    def _compose(**_kwargs) -> dict:
        attempts.append("ran")
        if outcomes:
            raise outcomes.pop(0)
        return {"ok": True, "diagnostics": []}

    monkeypatch.setattr(service, "compose_skills", _compose)

    first = service.request_compose(trigger="derivation:settings")
    assert first.failed is True
    assert isinstance(first.error, ComposeLockTimeout)
    assert attempts == ["ran"]

    second = service.request_compose(trigger="derivation:settings")
    assert second.status != "memoized", "a pass that never ran is not a memo"
    assert second.composed is True
    assert attempts == ["ran", "ran"]


def test_a_composer_diagnostic_is_remembered_until_the_inputs_move(
    project_root: Path, monkeypatch
) -> None:
    """The control for the case above: a pass that ran and reported `ok: False`
    is a verdict, and is not retried."""
    service = BackendService(project_root)
    service.initialize_project()
    attempts: list[str] = []

    monkeypatch.setattr(
        service,
        "compose_skills",
        lambda **_kwargs: (attempts.append("ran"), {"ok": False, "diagnostics": []})[1],
    )

    assert service.request_compose(trigger="derivation:settings").failed is True
    assert service.request_compose(trigger="derivation:settings").status == "memoized"
    assert attempts == ["ran"]
