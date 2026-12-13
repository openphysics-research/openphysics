"""Fresh-init host screen: absent capabilities are disabled at creation.

Capabilities seed enabled; ``initialize_project`` then runs the same screen
the wizard panel greys entries with and flips ``capabilities.<id>.enabled``
off for the ones the host cannot locate — before any composition or serve
reads the config. Parent capabilities only (a child composes through its
parent plus its own package probe, and its packages may be provisioned into
the project env after init), and only once: re-inits never revisit a user's
deliberate toggles.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _fake_availability(records: dict[str, dict]) -> dict[str, dict]:
    base = {"available": True, "venv_available": False, "active": True,
            "is_child": False, "parent_id": None}
    return {cap_id: {**base, **overrides} for cap_id, overrides in records.items()}


def test_absent_parents_disabled_at_fresh_init(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    monkeypatch.setattr(
        service,
        "_capability_availability",
        lambda settings: _fake_availability(
            {
                "mathematica": {"available": True},
                "julia": {"available": False, "venv_available": False},
                # Parent present, package absent: children stay enabled —
                # their packages may be provisioned after init, and
                # ``state.<child>_active`` already gates composition.
                "sympy": {
                    "available": False,
                    "is_child": True,
                    "parent_id": "python",
                },
            }
        ),
    )
    service.initialize_project()
    capabilities = service.store.load_config().get("capabilities") or {}
    assert capabilities["julia"]["enabled"] is False
    assert capabilities["mathematica"]["enabled"] is True
    assert capabilities["sympy"]["enabled"] is True
    # Attributed to the system in the change log — the user can see why.
    rows = service.store.get_change_log(limit=20)
    assert any(
        getattr(row, "actor", None) == "system"
        and getattr(row, "field", None) == "enabled"
        for row in rows
    )


def test_reinit_never_revisits_user_toggles(project_root: Path, monkeypatch) -> None:
    service = BackendService(project_root)
    monkeypatch.setattr(
        service,
        "_capability_availability",
        lambda settings: _fake_availability(
            {"julia": {"available": False, "venv_available": False}}
        ),
    )
    service.initialize_project()
    assert (
        service.store.load_config()["capabilities"]["julia"]["enabled"] is False
    )
    # The user deliberately enables it anyway (installing julia later).
    service.patch_config_setting(
        path="capabilities.julia.enabled", value=True, actor="human"
    )
    service.initialize_project()
    assert service.store.load_config()["capabilities"]["julia"]["enabled"] is True


def test_screening_error_fails_open(project_root: Path, monkeypatch) -> None:
    service = BackendService(project_root)

    def _boom(settings):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(service, "_capability_availability", _boom)
    service.initialize_project()
    capabilities = service.store.load_config().get("capabilities") or {}
    # Nothing stripped by a screening failure: the seeded defaults stand.
    for cap_id in ("mathematica", "julia", "latex"):
        assert capabilities[cap_id]["enabled"] is True