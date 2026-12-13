"""Verify the node inspector carries the flag-resolution flow.

The node inspector is the deep-Decide surface (UI/UX spec "Flag resolution"):
a flagged node shows a source/inherited badge with a downstream-affected count,
the two node-edit permission toggles, the salvage-vs-discard decision
pointing at the decision
guide, an "mention node «X»" assistant handoff, and the "clear the flag if there
is no issue" path. Every editable text (content / description / notes /
annotation bodies) edits in place as a smart-field (render-on-blur TeX), routed
through the human node-write surface. The client runtime lives in the vscode-free
view module (`nodeInspectorView.ts`, the smartFieldView convention); the panel
owns the host protocol.
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


NODE_INSPECTOR = EXTENSION_SRC / "panels" / "nodeInspectorPanel.ts"
NODE_INSPECTOR_VIEW = EXTENSION_SRC / "nodeInspectorView.ts"


def test_node_texts_edit_as_smartfields() -> None:
    """content + description + notes + annotations mount the smart-field
    component (no hand-rolled textarea + Save button), and their flushes route
    through the smart-field host protocol to the human write surface."""
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert "OPSmartField.mount(" in view
    assert "OPSmartField.init(vscode)" in view
    for field in ("description", "content", "notes"):
        assert f"'node:' + label + ':{field}'" in view
    assert "'ann:' + label + ':'" in view
    # spec "Cross-cutting UI mechanics": autosave retires plain Save buttons
    assert "Save Notes" not in view
    assert "save-notes" not in view
    panel = NODE_INSPECTOR.read_text(encoding="utf-8")
    assert "isSmartFieldSaveRequest(message)" in panel
    assert "this.handleSmartFieldSave(client, message)" in panel
    assert "saveHumanNodeText(" in panel
    assert "message.value, message.baseRevision" in panel
    assert "this.post(reply.type, reply.payload)" in panel
    assert 'if (reply.type !== "smartfield:saved") return;' in panel
    helper = (EXTENSION_SRC / "panels" / "nodeTextEdit.ts").read_text(encoding="utf-8")
    assert "revisionsConflict(baseRevision, current)" in helper
    assert "client.updateNode(label, payload)" in helper
    assert "return smartFieldSaved(fieldId, value)" in helper
    assert "client.updateAnnotation(" in panel


def test_flag_flow_shows_source_inherited_and_downstream() -> None:
    """A flagged node distinguishes a source tip (with downstream-affected count)
    from an inherited flag (naming + linking the originating node)."""
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert "flag-flow" in view
    assert "downstream_affected" in view
    assert "flag_source_label" in view
    # inherited flags point back at the tip rather than offering in-place repair
    assert "Inherited from" in view


def test_flag_flow_has_repair_toggle_and_decision_guide() -> None:
    """The flag card carries both node-edit permission toggles, the
    salvage/discard decision, the decision-guide invocation, and the
    clear-flag-if-no-issue path.

    Two toggles, not one: `flag_repair_mode` opens this flagged node, and
    `auto_node_edits` opens any verified node. They write by different routes —
    the first has a dedicated daemon route, the second goes through the generic
    settings patch — so the panel's two write calls are asserted separately."""
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert "flagRepairToggle" in view
    assert "toggle-flag-repair" in view
    assert "autoNodeEditsToggle" in view
    assert "toggle-auto-node-edits" in view
    assert "RESOLVE_FLAG_GUIDE" in view
    assert "Salvage" in view and "Discard" in view
    assert 'data-action="clear-flag"' in view
    panel = NODE_INSPECTOR.read_text(encoding="utf-8")
    assert "client.updateFlagRepairMode(" in panel
    assert 'client.patchSetting("workflow.auto_node_edits"' in panel


def test_inspector_surfaces_the_upstream_scope() -> None:
    """The deep surface carries the workbench scope strip's upstream context —
    in-scope variables, standing (cumulative) assumptions, shadowing warnings —
    fetched from GET /node/{label}/context and rendered source-linked, alongside
    the node's own assumptions list."""
    panel = NODE_INSPECTOR.read_text(encoding="utf-8")
    assert "client.nodeContext(" in panel
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert "cumulative_variables" in view
    assert "cumulative_assumptions" in view
    assert "shadowing_warnings" in view
    assert "adds assumptions" in view


def test_inspector_link_hover_rings_the_graph() -> None:
    """Resting on a rests-on row / supports chip rings exactly that node in the
    graph viewer — the workbench link-hover effect, cross-panel. The chain:
    view mouseenter → panel hover-node → graphPanel.hoverHighlight →
    webview hover-highlight → policy highlight-node (no pin, no camera move)."""
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert "mouseenter" in view
    assert "hover-node" in view
    panel = NODE_INSPECTOR.read_text(encoding="utf-8")
    assert '"hover-node"' in panel
    assert "hoverHighlightGraph" in panel
    graph_panel = (EXTENSION_SRC / "panels" / "graphPanel.ts").read_text(encoding="utf-8")
    assert "hoverHighlight" in graph_panel
    assert '"hover-highlight"' in graph_panel
    webview_main = (EXTENSION_SRC / "webview" / "graph" / "main.ts").read_text(encoding="utf-8")
    assert '"hover-highlight"' in webview_main
    assert "highlight-node" in webview_main


def test_view_module_is_vscode_free() -> None:
    """The view ships as strings from a vscode-free module so node:test renders
    it in jsdom and the dev harness can assemble a browser page from it."""
    view = NODE_INSPECTOR_VIEW.read_text(encoding="utf-8")
    assert 'from "vscode"' not in view
    panel = NODE_INSPECTOR.read_text(encoding="utf-8")
    assert "nodeInspectorClientScript()" in panel
    assert "nodeInspectorStyles()" in panel
