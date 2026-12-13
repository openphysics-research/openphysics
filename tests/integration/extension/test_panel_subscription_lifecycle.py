"""Regression: typed-event subscriptions survive panel close + reopen.

Typed-subscription panels register their SSE subscriptions through
``OpenPhysicsWebviewPanel.attachSubscriptions`` rather than directly in
their constructor. The base class invokes ``attachSubscriptions`` from
``ensurePanel`` (on initial open and every reopen) and drops the
returned unsubscribe callbacks on dispose. Without this lifecycle,
panel subscriptions registered in the constructor would be discarded on
the first user close and never re-attached — leaving panels deaf to
SSE updates after a single close + reopen.

This test checks the contract two ways:

1. Each typed-subscription panel implements ``attachSubscriptions`` (not raw
   ``registry.subscribe`` in its constructor body).
2. The base class actually wires that hook into ``ensurePanel`` and the
   dispose path.
"""

from __future__ import annotations

import re

from .conftest import EXTENSION_SRC


PANEL_FILES = [
    "dashboardPanel.ts",
    "clusterGraphPanel.ts",
]


def test_each_panel_uses_attach_subscriptions_hook() -> None:
    for filename in PANEL_FILES:
        source = (EXTENSION_SRC / "panels" / filename).read_text(encoding="utf-8")
        assert "attachSubscriptions" in source, (
            f"{filename} must implement attachSubscriptions() so the "
            f"base class can re-register typed-event subscriptions on "
            f"every panel reopen. Subscribing in the constructor leaks "
            f"deaf panels after the first close."
        )


def test_panels_do_not_subscribe_in_constructor_body() -> None:
    """Any direct ``registry.subscribe(`` call inside a constructor
    body is the lifecycle bug we are guarding against."""
    constructor_pattern = re.compile(
        r"constructor\s*\([^)]*\)\s*\{(?P<body>.*?)^\s*\}",
        re.DOTALL | re.MULTILINE,
    )
    for filename in PANEL_FILES:
        source = (EXTENSION_SRC / "panels" / filename).read_text(encoding="utf-8")
        match = constructor_pattern.search(source)
        if not match:
            continue
        body = match.group("body")
        assert "registry.subscribe" not in body, (
            f"{filename} subscribes to typed events inside its "
            f"constructor body. Move the subscription into "
            f"attachSubscriptions so the base class can re-register on "
            f"reopen."
        )


def test_base_class_wires_attach_subscriptions_into_lifecycle() -> None:
    source = (EXTENSION_SRC / "panels" / "webviewPanelBase.ts").read_text(encoding="utf-8")
    assert "attachSubscriptions" in source, (
        "Base class must declare the attachSubscriptions hook."
    )
    assert "activeSubscriptions" in source, (
        "Base class must track active subscriptions so it can dispose them."
    )
    # ensurePanel calls attachSubscriptions on every (re)create.
    assert re.search(r"this\.attachSubscriptions\s*\(\s*\)", source), (
        "ensurePanel must invoke attachSubscriptions when the webview "
        "panel is created (and re-created on reopen)."
    )
    # disposePanel cleans up the subscriptions to avoid leaks.
    assert "activeSubscriptions.splice(0)" in source, (
        "disposePanel must drop the active subscriptions so reopens "
        "start with a fresh set."
    )
