"""Verify the audit view — the activity pulse's full counterpart (4c).

Reframed from the old per-session diff (UI/UX spec "Own-webviews" — Audit view):
the complete change-log with the pulse's type/actor filters **plus** group-by
(target / session / time) and a time-window ("last X hours"). It rides the
filtered/grouped change-log read (#84) and reuses the pulse's pure projection
helpers so a row reads identically in both surfaces.
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


AUDIT_PANEL = EXTENSION_SRC / "panels" / "auditPanel.ts"


def test_audit_panel_exists_and_session_diff_is_retired() -> None:
    assert AUDIT_PANEL.exists(), "auditPanel.ts must exist (reframed session-diff)."
    assert not (EXTENSION_SRC / "panels" / "sessionDiffPanel.ts").exists(), (
        "sessionDiffPanel.ts is reframed into the audit view and must be removed."
    )


def test_audit_reads_filtered_grouped_change_log() -> None:
    """The audit fetches the change-log read (#84) with a time-window (since) and
    a group-by, the audit-specific powers over the pulse."""
    source = AUDIT_PANEL.read_text(encoding="utf-8")
    assert "client.changes(" in source
    assert "since" in source
    assert "groupBy" in source
    # group-by offers target / session / time
    for key in ("target", "session", "time"):
        assert f'"{key}"' in source


def test_audit_reuses_pulse_projection_helpers() -> None:
    """Rows project through the same dashboardModel helpers as the pulse, so the
    two surfaces read identically."""
    source = AUDIT_PANEL.read_text(encoding="utf-8")
    assert 'from "../dashboardModel"' in source
    for helper in ("changeSummary", "changeCategory", "coarseActor"):
        assert helper in source


def test_audit_has_window_filters_and_deeplink() -> None:
    """Time-window + category + coarse-actor filters, and a node deep-link."""
    source = AUDIT_PANEL.read_text(encoding="utf-8")
    assert "set-window" in source
    assert "set-group" in source
    assert "hiddenCats" in source and "hiddenActors" in source
    assert "open-node" in source
