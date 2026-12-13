"""Verify the dashboard target card exposes an editable per-card form.

The target card edits label / deliverables / suggested stages (and the additional
fields behind the "more" sub-disclosure) as **smart-fields** — TeX
render-on-blur, autosave, no Save button — while type / make_plan are
discrete controls. Every write routes through the typed client surface so
``POST /target/{id}/update`` handles persistence (the same daemon path as
agent-driven writes).
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


DASHBOARD_PANEL = EXTENSION_SRC / "panels" / "dashboardPanel.ts"
WIZARD_PANEL = EXTENSION_SRC / "panels" / "wizardPanel.ts"
TARGET_EDITOR = EXTENSION_SRC / "panels" / "targetEditor.ts"


def test_target_card_edits_text_fields_as_smartfields() -> None:
    """label / deliverables / suggested stages (+ the secondary fields) are smart-field
    editors, declared in the shared ``TARGET_FIELD_SPECS`` (``targetEditor.ts``,
    embedded into the dashboard webview as ``TARGET_FIELDS``) and mounted via
    OPSmartField in the dashboard."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert "OPSmartField.mount(" in source, (
        "Target text fields must mount the smart-field component "
        "(TeX render-on-blur), not a plain textarea."
    )
    specs = TARGET_EDITOR.read_text(encoding="utf-8")
    for field in ("label", "deliverables", "suggested_stages"):
        assert f'field: "{field}"' in specs, (
            f"TARGET_FIELD_SPECS must declare the {field!r} smart-field."
        )
    # The mount placeholders carry a target-scoped field id the host parses.
    assert "data-sf-id=\"target:" in source


def test_target_card_routes_writes_through_update_target() -> None:
    """Smart-field flushes route to ``postTargetUpdate`` via the host's
    ``isSmartFieldSaveRequest`` handler; the discrete type / make_plan controls
    use the ``target-update`` message — both hit ``POST /target/{id}/update``."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert "isSmartFieldSaveRequest(message)" in source
    assert "client.postTargetUpdate(" in source
    assert "'target-update'" in source


def test_suggested_stages_are_ordered_editable_rows_without_checkboxes() -> None:
    """Both target editors present ``suggested_stages`` as an ordered set of
    independently editable smart-fields with point-of-use
    help, not a completion checklist."""
    specs = TARGET_EDITOR.read_text(encoding="utf-8")
    assert 'label: "Suggested stages"' in specs
    assert "SUGGESTED_STAGES_HELP" in specs
    for panel in (DASHBOARD_PANEL, WIZARD_PANEL):
        source = panel.read_text(encoding="utf-8")
        assert 'class="op-stage-list"' in source
        assert "data-stage-mount" in source
        assert "target-step-toggle" not in source
        assert "data-step-check" not in source


def test_target_card_carries_target_id_in_dom() -> None:
    """Each card root carries ``data-id`` so the handlers can identify which
    card a toggle / edit / lifecycle action mutates."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert 'data-id="' in source
    assert "data-sf-mount" in source
    assert 'data-act="toggle"' in source
    assert 'data-act="delete"' in source


def test_add_target_creates_an_expanded_draft() -> None:
    """The Add button creates an empty *draft* (placeholder label) and opens it
    expanded for immediate editing — no label text-input up front."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert 'state: "draft"' in source, (
        "A newly added target must be created in draft state (not a "
        "dispatchable-looking empty ready target)."
    )
    assert "expand-new" in source, (
        "The host must tell the webview to open the new card expanded."
    )
    assert 'id="newLabel"' not in source, (
        "The add flow is a single button — no up-front label text input."
    )
