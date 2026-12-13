"""Verify the dashboard target-card webview renders all six target states.

The dashboard's primary surface is a target-card list keyed off
``targets.state``. The state machine (``vocab.py``: ``TARGET_STATE``) defines
six states: ``draft``, ``ready``, ``queued``, ``inflight``, ``blocked``,
``completed``. The card template uses ``data-state="<state>"`` plus per-state
``pill state-X`` classes — if a state ever appears in the schema but is missing
from the template, the card silently renders without a colored badge.

The target-card visual system (per-state and per-type pill styles, the
``data-state`` opacity rules) lives in ``panels/targetEditor.ts``'s
``targetEditorStyles()``, shared verbatim by the dashboard board and the
init wizard so the two surfaces cannot drift. These tests assert that source
of truth carries a style for every state/type, and that the dashboard pulls
``targetEditorStyles()`` into its ``<style>`` block so the shared styles
actually reach the rendered card. Also asserts the dashboard
reads/writes through the typed client surface (targets + attention inbox +
activity-pulse changes), not raw fetch literals, and that the per-state card
affordances the daemon's own attention items point the user at (Accept blocked)
and the write-response signals it attaches (``revision_warning``) are present.
"""

from __future__ import annotations

import re

from .conftest import EXTENSION_SRC


DASHBOARD_PANEL = EXTENSION_SRC / "panels" / "dashboardPanel.ts"
TARGET_EDITOR = EXTENSION_SRC / "panels" / "targetEditor.ts"
BACKEND_CLIENT = EXTENSION_SRC / "backendClient.ts"


def test_dashboard_renders_every_target_state() -> None:
    styles = TARGET_EDITOR.read_text(encoding="utf-8")
    expected_states = {"draft", "ready", "queued", "inflight", "blocked", "completed"}
    rendered = set(re.findall(r"\.pill\.state-(\w+)", styles))
    missing = expected_states - rendered
    assert not missing, (
        f"Shared target-card styles are missing state styles for: "
        f"{missing}. The state set comes from store/targets.py:_TARGET_STATES "
        f"and targetEditorStyles() uses .pill.state-<state> classes."
    )
    extra = rendered - expected_states
    assert not extra, (
        f"Shared target-card styles reference state styles that "
        f"are not in the contract: {extra}. The schema currently allows "
        f"{sorted(expected_states)}; remove the stale class or extend the "
        f"schema first."
    )
    # The shared styles only protect the card if the dashboard pulls them in.
    assert "targetEditorStyles()" in DASHBOARD_PANEL.read_text(encoding="utf-8"), (
        "dashboardPanel.ts must interpolate targetEditorStyles() into its "
        "<style> block, or the shared per-state pills never reach the card."
    )


def test_dashboard_renders_both_target_types() -> None:
    """``type`` is ``essential`` or ``stretch`` per types.ts. The pill classes
    follow ``.pill.type-<type>`` in the shared ``targetEditorStyles()``. Same
    drift logic as the state assertion above."""
    styles = TARGET_EDITOR.read_text(encoding="utf-8")
    expected_types = {"essential", "stretch"}
    rendered = set(re.findall(r"\.pill\.type-(\w+)", styles))
    missing = expected_types - rendered
    assert not missing, (
        f"Shared target-card styles are missing type-pill styles for: {missing}."
    )


def test_dashboard_card_state_attribute_drives_styling() -> None:
    """The card root carries ``data-state`` (dashboard markup) so the per-state
    opacity rule (e.g. complete cards greyed out) works without inline styles;
    the matching ``.target-card[data-state="…"]`` CSS rules live in the shared
    ``targetEditorStyles()``."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert "data-state=" in source, (
        "Dashboard target card root must set data-state so per-state "
        "CSS selectors apply."
    )
    # data-state="completed" → greyed; data-state="inflight" → highlighted.
    styles = TARGET_EDITOR.read_text(encoding="utf-8")
    assert '.target-card[data-state="completed"]' in styles
    assert '.target-card[data-state="inflight"]' in styles


def test_dashboard_uses_typed_client_surface() -> None:
    """The dashboard reads its three surfaces through typed client
    methods — the targets board (``listTargets``), the attention inbox
    (``attention``), and the activity pulse (``changes``) — rather than poking
    ``post`` / ``get`` literals. Keeps endpoint-drift coverage honest. The
    retired Phase / Workflow / Guidance setting cards (now the Settings + Guidance
    webviews) must not reappear."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    for method in ("client.listTargets", "client.attention(", "client.changes("):
        assert method in source, (
            f"Dashboard must read through {method} rather than a raw fetch."
        )
    # The dashboard no longer hosts the settings cards 3d folded into the
    # Settings webview.
    assert "updateWorkflowSettings" not in source
    assert "updateWorkflowFeatureSettings" not in source


def test_dashboard_client_methods_exist_on_backend_client() -> None:
    """Mirror check: the typed methods the dashboard relies on must
    exist in backendClient.ts."""
    source = BACKEND_CLIENT.read_text(encoding="utf-8")
    for method in (
        "listTargets",
        "attention",
        "ackAttentionItem",
        "changes",
        "setTargetActive",
        "transitionTarget",
        "deleteTarget",
    ):
        assert re.search(rf"\b{method}\(", source), (
            f"backendClient.ts is missing method '{method}' that "
            f"dashboardPanel.ts depends on."
        )


def test_dashboard_active_toggle_calls_set_target_active() -> None:
    """The active toggle on target cards must route through the dedicated
    ``setTargetActive`` client method (and ``POST /target/{id}/active``), not
    ``postTargetUpdate`` — the agent-facing update endpoint strips ``active`` by
    contract (data-model.md). The webview dispatches a ``target-active`` message
    carrying the boolean."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert "client.setTargetActive(" in source, (
        "Dashboard active toggle must call client.setTargetActive — "
        "the agent-facing /target/{id}/update endpoint strips the "
        "'active' field by contract."
    )
    assert "'target-active'" in source, (
        "Webview JS must postMessage type 'target-active' to trigger the "
        "dedicated active-toggle handler."
    )


def test_blocked_card_offers_accept_blocked() -> None:
    """``POST /target/{id}/accept-blocked`` is human/dashboard-exclusive: agents
    surface the option (the tier-1 blocked-target attention item's body names
    "Accept blocked" verbatim), the human commits it behind a confirm dialog. The
    board is the only surface that can commit it, so a blocked card must offer
    it — otherwise the daemon instructs the user to press a button that does not
    exist."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert 'data-act="accept-blocked"' in source, (
        "The blocked target card must render an Accept-blocked control; the "
        "daemon's blocked-target attention item tells the user to press it."
    )
    assert "'target-accept-blocked'" in source, (
        "The webview must postMessage 'target-accept-blocked' so the host can "
        "run the confirm dialog the contract requires."
    )
    assert "client.acceptBlockedTarget(" in source, (
        "The host handler must commit through the typed client method."
    )
    assert "acceptBlockedConfirmationMessage(" in source, (
        "accept-blocked is committed behind a confirm dialog by contract "
        "(daemon-api-contract.md §Targets)."
    )
    client = BACKEND_CLIENT.read_text(encoding="utf-8")
    assert "/accept-blocked" in client, (
        "backendClient.ts is missing the /target/{id}/accept-blocked call."
    )


def test_target_write_paths_surface_revision_warning() -> None:
    """A substantive content edit (or a pending-edit accept) on a target with
    current-revision work bumps the target revision and supersedes that
    revision's briefs / reports / (pre)nodes. The daemon attaches a
    ``revision_warning`` to the returned row for exactly this reason
    (``store/targets.py`` ``target_update`` / ``resolve_target_pending_edit``,
    forwarded by ``daemon.py``); the MCP formatter shows it to the agent, so the
    dashboard dropping it would leave the human the only party unaware their
    edit superseded in-flight work."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert "surfaceRevisionWarning(" in source, (
        "Dashboard target-write paths must inspect the returned row's "
        "revision_warning; a bump must not look like an ordinary save."
    )
    types_source = (EXTENSION_SRC / "types.ts").read_text(encoding="utf-8")
    assert "revision_warning" in types_source, (
        "TargetRow must type revision_warning, or the write paths cannot read it."
    )


def test_dashboard_has_no_setting_cards() -> None:
    """3d folds the dashboard's Phase / Workflow / Project-Guidance setting cards
    into the Settings + Guidance webviews, and retires the staffing entry point.
    The rebuilt dashboard must host none of them — no mode selector, no
    workflow-settings write, no workflow-features / staffing wiring."""
    source = DASHBOARD_PANEL.read_text(encoding="utf-8")
    assert '<select id="mode">' not in source
    assert "MODE_MEMBERS" not in source
    assert "apply-workflow" not in source
    assert "apply-workflow-features" not in source
    assert "open-staffing" not in source
