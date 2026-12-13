"""``setting.get_wizard_state``: the one-call bootstrap read and its render."""

from openphysics.formatting.setting import format_setting_get_wizard_state
from openphysics.service import BackendService


def test_get_wizard_state_serves_the_full_bootstrap_read(project_root) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    payload = service.get_wizard_state()
    assert payload["wizard_active"] is True
    assert payload["research_question"] == ""
    assert payload["conventions"] == []
    assert "python" in payload["capabilities"]
    assert set(payload["capabilities"]["python"]) == {
        "enabled",
        "available",
        "active",
    }
    assert payload["onboarded_files"] == []
    assert payload["onboarded_transcripts"] == []
    assert payload["targets"] == []
    assert payload["guidance_entries"] == []


def test_format_wizard_state_marks_stances_and_never_short_circuits() -> None:
    # The onboarded material must render after Finish Setup too — the wizard
    # guide's onboarded-material step runs post-completion, so a completed
    # wizard must not truncate the payload (the old draft formatter did).
    text = format_setting_get_wizard_state(
        {
            "wizard_active": False,
            "research_question": "Locality of $T\\bar T$-deformed CFTs",
            "conventions": ["mostly-plus metric"],
            "capabilities": {
                "python": {"enabled": True, "available": True, "active": True},
                "maple": {"enabled": True, "available": False, "active": False},
            },
            "onboarded_files": [
                {"path": "openphysics-imports/a.md", "build_policy": "buildable"},
                {"path": "openphysics-imports/b.md", "build_policy": "do_not_build"},
            ],
            "onboarded_transcripts": [
                {
                    "share_url": "https://example.invalid/c/1",
                    "source": "claude",
                    "title": "Deformed CFT chat",
                    "status": "imported",
                }
            ],
            "targets": [{"label": "SEED_A", "state": "ready"}],
            "guidance_entries": [{"title": "lesson", "enabled": True}],
        }
    )
    assert "Wizard: finished" in text
    assert "openphysics-imports/b.md [do not build upon]" in text
    assert "openphysics-imports/a.md" in text
    assert "a.md [do not build upon]" not in text
    assert "maple: enabled, unavailable on this host" in text
    assert "Deformed CFT chat [imported]" in text
    assert "SEED_A [ready]" in text
    assert "Guidance entries: 1 (1 enabled)" in text
