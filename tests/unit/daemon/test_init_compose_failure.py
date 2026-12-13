"""A failed initialization compose fails ``POST /project/initialize``.

Initialization exists to produce a project whose harness has configured agents
to run. A composition failure swallowed there left the wizard reporting success
over a project with no composed role bundles on disk
(``best-effort-vs-must-succeed-classification``, ruled 2026-09-12). The route
now returns the ``_compose`` operation failure in the same validation envelope
provider setup already uses, with the project left on disk so a resubmit
retries.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.skills.compose_coordinator import ComposeOutcome


_INIT_PAYLOAD = {"provider": "claude_code", "assistant_orchestrator": "split"}


def _route_endpoint(app, path: str, method: str):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(
            route, "methods", set()
        ):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def _failed_outcome() -> ComposeOutcome:
    return ComposeOutcome(
        status="composed",
        result={
            "ok": False,
            "diagnostics": [
                {"severity": "warning", "code": "W1", "message": "cosmetic"},
                {
                    "severity": "error",
                    "code": "missing_fragment",
                    "message": "fragment 'x' is not in the library",
                },
            ],
        },
    )


def test_a_failed_compose_returns_the_compose_envelope_with_the_project_on_disk(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = BackendService(project_root, process="daemon")
    monkeypatch.setattr(
        BackendService, "request_compose", lambda self, **kwargs: _failed_outcome()
    )
    app = create_app(service=backend)

    response = _route_endpoint(app, "/project/initialize", "POST")(
        payload=dict(_INIT_PAYLOAD)
    )

    assert response == {
        "ok": False,
        "errors": [
            {
                "field": "_compose",
                "message": (
                    "Skill composition failed: missing_fragment: fragment 'x' "
                    "is not in the library. The project was created; fix the "
                    "cause and submit again to compose."
                ),
            }
        ],
    }
    # No rollback: the project stays so a resubmit — or OpenPhysics: Compose
    # Skills — can retry the compose against it.
    assert (project_root / ".openphysics" / "config.json").exists()
    assert backend.initialized() is True


def test_a_resubmit_after_the_cause_is_fixed_composes_and_succeeds(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = BackendService(project_root, process="daemon")
    outcomes = [_failed_outcome()]
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: outcomes.pop(0)
        if outcomes
        else ComposeOutcome(status="composed", result={"ok": True, "diagnostics": []}),
    )
    app = create_app(service=backend)
    initialize = _route_endpoint(app, "/project/initialize", "POST")

    assert initialize(payload=dict(_INIT_PAYLOAD))["ok"] is False
    assert backend.paths.initialization_pending_path.is_file()
    second = initialize(payload=dict(_INIT_PAYLOAD))
    assert second.get("ok") is not False
    assert second["initialized"] is True


def test_a_resubmit_retries_a_failed_first_compose_with_the_same_inputs(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = BackendService(project_root, process="daemon")
    compose = backend._compose_seam_pass
    fail = True

    def compose_once_fixed(trigger, options):
        if fail:
            return _failed_outcome().result
        return compose(trigger, options)

    monkeypatch.setattr(backend, "_compose_seam_pass", compose_once_fixed)
    initialize = _route_endpoint(create_app(service=backend), "/project/initialize", "POST")

    assert initialize(payload=dict(_INIT_PAYLOAD))["ok"] is False
    fail = False
    assert initialize(payload=dict(_INIT_PAYLOAD))["ok"] is True
    assert not backend.paths.initialization_pending_path.exists()


def test_compose_skills_clears_a_pending_first_compose(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = BackendService(project_root, process="daemon")
    app = create_app(service=backend)
    initialize = _route_endpoint(app, "/project/initialize", "POST")
    compose = _route_endpoint(app, "/skills/compose", "POST")
    with monkeypatch.context() as patch:
        patch.setattr(backend, "request_compose", lambda **kwargs: _failed_outcome())
        assert initialize(payload=dict(_INIT_PAYLOAD))["ok"] is False

    assert compose(payload={})["ok"] is True
    assert not backend.paths.initialization_pending_path.exists()


def test_the_wizard_renders_an_underscore_field_as_a_bare_sentence() -> None:
    """The panel's Step-1 error list prints ``field: message`` for a form
    field and the sentence alone for an operation failure."""
    source = (
        Path(__file__).resolve().parents[3]
        / "openphysics-extension"
        / "src"
        / "panels"
        / "wizardPanel.ts"
    ).read_text(encoding="utf-8")
    assert "const named = issue.field && !String(issue.field).startsWith('_');" in source
