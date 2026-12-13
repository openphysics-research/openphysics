"""Settings changes recompose the bundle reactively (DF2-1 closure).

The composed skill bundle declares ``settings`` among its inputs, so a settings
revision change drives a recompose through ``reconcile_derivations`` — the path
the daemon SSE loop runs each tick — exactly as a skill-source change does. The
mutators themselves stay thin; recompose is reactive on the dependency graph,
not wired at each setting's mutation site.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _spy_compose(service: BackendService, triggers: list[str], monkeypatch) -> None:
    original = service.request_compose

    def spy(*, trigger: str, **kwargs):
        triggers.append(trigger)
        return original(trigger=trigger, **kwargs)

    monkeypatch.setattr(service, "request_compose", spy)


def test_first_reconcile_primes_without_recompose(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    triggers: list[str] = []
    _spy_compose(service, triggers, monkeypatch)

    service.reconcile_derivations({"skills": 1, "settings": 1})
    assert triggers == []


def test_settings_change_triggers_recompose(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    triggers: list[str] = []
    _spy_compose(service, triggers, monkeypatch)

    service.reconcile_derivations({"skills": 1, "settings": 1})
    service.reconcile_derivations({"skills": 1, "settings": 2})

    assert triggers == ["derivation:settings"]


def test_skill_source_change_triggers_recompose(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    triggers: list[str] = []
    _spy_compose(service, triggers, monkeypatch)

    service.reconcile_derivations({"skills": (1, 0.0), "settings": 1})
    service.reconcile_derivations({"skills": (2, 1.0), "settings": 1})

    assert triggers == ["derivation:skills"]


def test_unchanged_inputs_do_not_recompose(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    triggers: list[str] = []
    _spy_compose(service, triggers, monkeypatch)

    service.reconcile_derivations({"skills": 1, "settings": 1})
    service.reconcile_derivations({"skills": 1, "settings": 1})

    assert triggers == []


def test_real_config_change_recomposes_once_and_guards_double(
    project_root: Path, monkeypatch
) -> None:
    """A config write the daemon owns bumps the real ``settings`` revision, so a
    reconcile against ``_composition_revisions`` recomposes exactly once — and the
    next tick no-ops. This is the no-double guard the synchronous write path (A,
    ``_wrap``) and the background reconciler (B, ``_reconcile_loop``) share."""
    from openphysics.daemon import _composition_revisions

    service = BackendService(project_root)
    service.initialize_project()

    triggers: list[str] = []
    _spy_compose(service, triggers, monkeypatch)

    # Prime against the post-init baseline (no recompose).
    service.reconcile_derivations(_composition_revisions(service))
    assert triggers == []

    # (A) A real staffing change bumps the settings revision -> recompose once.
    service.update_staff_setting(
        [
            {"uid": "m", "slot": "main", "enabled": True, "roles": ["assistant", "orchestrator"]},
            {"uid": "c", "slot": "subagent", "enabled": True, "roles": ["calculator"]},
        ]
    )
    service.reconcile_derivations(_composition_revisions(service))
    assert triggers == ["derivation:settings"]

    # (B) The next tick sees no further change -> no double recompose.
    service.reconcile_derivations(_composition_revisions(service))
    assert triggers == ["derivation:settings"]
