"""The `skills` recomposing row is one sentence, written once.

The wizard shows its own status line while the daemon says a project's skills
are being recomposed, and it recognizes that state by matching the readiness
row's message exactly — there is no structured flag on the envelope to read.
So the daemon's sentence and the extension's copy of it must agree byte for
byte, or the wizard silently stops reporting the refresh.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


_MESSAGE = (
    "Skills are being recomposed for this project; agent files refresh in a moment."
)


def _wizard_panel_source() -> str:
    root = Path(__file__).resolve().parents[2].parent
    return (root / "openphysics-extension" / "src" / "panels" / "wizardPanel.ts").read_text(
        encoding="utf-8"
    )


def test_the_daemon_emits_the_recomposing_sentence(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    # Hold a demand at the seam so the row reports the pass rather than the
    # hashes.
    service.compose_coordinator._spawn = lambda target, name: None
    service.request_compose(trigger="test", wait=False, _repair_external_drift=True)

    row = next(
        check
        for check in service.readiness()["checks"]
        if check["id"] == "skills"
    )
    assert row["status"] == "warning"
    assert row["message"] == _MESSAGE


def test_the_extension_matches_the_same_sentence() -> None:
    source = _wizard_panel_source()
    assert f'"{_MESSAGE}"' in source, (
        "the wizard's SKILLS_RECOMPOSING_MESSAGE must be the daemon's sentence"
    )
