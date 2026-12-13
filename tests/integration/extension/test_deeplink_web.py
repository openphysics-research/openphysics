"""Verify the deep-link web and the light-refined survivors (4f).

UI/UX spec "Own-webviews" (Deep-link web): inbox flag -> Node inspector,
inbox lesson -> Guidance, inbox/board target -> target editor, pulse event ->
Node inspector / Audit view, graph-growth card -> Graph viewer. Graph viewer,
Cluster graph, and References survive as deep-link targets (open at a node).
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


DASHBOARD = EXTENSION_SRC / "panels" / "dashboardPanel.ts"
GRAPH = EXTENSION_SRC / "panels" / "graphPanel.ts"
GRAPH_WEBVIEW = EXTENSION_SRC / "webview" / "graph"


def test_dashboard_graph_growth_card_links_to_graph_viewer() -> None:
    source = DASHBOARD.read_text(encoding="utf-8")
    assert 'id="graphGrowth"' in source
    assert "renderGrowth" in source
    assert '"open-graph"' in source
    assert 'executeCommand("openphysics.openGraphViewer")' in source


def test_dashboard_pulse_see_all_opens_audit_view() -> None:
    source = DASHBOARD.read_text(encoding="utf-8")
    assert 'id="pulseSeeAll"' in source
    assert '"open-audit"' in source
    assert 'executeCommand("openphysics.openAuditView")' in source


def test_dashboard_deeplink_web_covers_each_surface() -> None:
    """Every spec'd dashboard deep-link routes to its surface."""
    source = DASHBOARD.read_text(encoding="utf-8")
    # inbox flag / pulse node -> node inspector
    assert 'executeCommand("openphysics.openNodeInspector"' in source
    # inbox lesson -> guidance (with entry id)
    assert 'executeCommand("openphysics.editProjectGuidance"' in source
    # inbox / board target -> target editor (the board card)
    assert "focusTarget(" in source


def test_graph_viewer_is_a_deeplink_target() -> None:
    """The graph viewer opens at a node — centers + highlights it on focus."""
    source = GRAPH.read_text(encoding="utf-8")
    assert "open(focusLabel" in source
    assert '"focus"' in source
    webview = (GRAPH_WEBVIEW / "main.ts").read_text(encoding="utf-8")
    assert '"focus"' in webview
    adapter = (GRAPH_WEBVIEW / "adapter.ts").read_text(encoding="utf-8")
    assert "cy.animate(" in adapter
