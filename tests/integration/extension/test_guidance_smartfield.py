"""Verify the Guidance panel adopts the smart-field and integrates lessons (4d).

UI/UX spec "Own-webviews" — Guidance: entries edit in place as smart-fields
(autosave, no Save button); inbox **lessons** (disabled, agent-authored entries)
deep-link here to be integrated by editing + enabling, or dismissed from the
inbox.
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


GUIDANCE_PANEL = EXTENSION_SRC / "panels" / "projectGuidancePanel.ts"
DASHBOARD_PANEL = EXTENSION_SRC / "panels" / "dashboardPanel.ts"


def test_guidance_entries_edit_as_smartfields_autosave() -> None:
    source = GUIDANCE_PANEL.read_text(encoding="utf-8")
    assert "OPSmartField.mount(" in source
    assert "OPSmartField.init(vscode)" in source
    assert 'data-sf-id="guidance:' in source
    # autosave: the Save button is gone, flushes route through the smart-field
    assert 'id="save"' not in source
    assert "isSmartFieldSaveRequest(message)" in source
    assert "updateProjectGuidance(" in source


def test_guidance_integrates_inbox_lessons() -> None:
    """A pending lesson (disabled + author_kind agent) is flagged for integration
    and dismissable; the panel opens focused on the deep-linked entry."""
    source = GUIDANCE_PANEL.read_text(encoding="utf-8")
    assert "author_kind === 'agent'" in source
    assert "lesson-banner" in source
    assert "dismiss-lesson" in source
    assert "ackAttentionItem(" in source
    # deep-link focus
    assert "focusEntryId" in source
    assert "open(entryId" in source


def test_dashboard_forwards_lesson_entry_id_to_guidance() -> None:
    """The inbox lesson deep-link carries its entry id into the guidance command."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert 'executeCommand("openphysics.editProjectGuidance", String(message.entryId' in source
