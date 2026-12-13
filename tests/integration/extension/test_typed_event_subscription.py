"""Verify each typed-subscription panel registers a typed SSE subscription.

Panels declare their data dependencies as typed-event subscriptions
through ``TypedEventRegistry`` so the central SSE dispatcher only
triggers the re-fetch that actually invalidated.

Subagent traversal is too coarse here — we want a deterministic source
check that fails the build if a panel quietly stops subscribing (or
subscribes to an event the daemon does not emit). We assert the regex
shape ``registry.subscribe("<known_event>", ...)`` shows up in each
new panel file with the correct event names per
``daemon-api-contract.md`` §SSE.
"""

from __future__ import annotations

import re

from .conftest import EXTENSION_SRC


PANEL_SUBSCRIPTIONS: dict[str, set[str]] = {
    # The dashboard reloads the inbox on attention/target bumps and the
    # pulse on change/node bumps, plus settings for the status strip.
    "dashboardPanel.ts": {
        "targets_changed",
        "settings_changed",
        "attention_changed",
        "changes_changed",
    },
    "clusterGraphPanel.ts": {"cluster_graph_changed", "nodes_changed"},
}


_KNOWN_EVENTS = {
    "hello",
    "skill_library_reloaded",
    "targets_changed",
    "guidance_changed",
    "nodes_changed",
    "briefs_changed",
    "cluster_graph_changed",
    "settings_changed",
    "changes_changed",
    "attention_changed",
    "state_changed",
    "heartbeat",
}


_SUBSCRIBE_PATTERN = re.compile(r"""registry\.subscribe\(\s*["']([^"']+)["']""")
_STRING_LITERAL = re.compile(r"""["']([A-Za-z_]+)["']""")
_ARRAY_SUBSCRIBE = re.compile(r"""\.subscribe\(\s*[A-Za-z_]\w*\s*,""")


def _subscribed_events(source: str) -> set[str]:
    """The typed events a panel subscribes to.

    Most panels subscribe with literal names (``registry.subscribe("x", …)``).
    The dashboard instead iterates a typed ``OpenPhysicsEventName[]``
    and forwards the loop variable, so when a panel does ``subscribe(<ident>, …)``
    we additionally harvest the known-event string literals it lists (the array
    is `OpenPhysicsEventName[]`, so TS already rejects an unknown name there).
    """
    events = set(_SUBSCRIBE_PATTERN.findall(source))
    if _ARRAY_SUBSCRIBE.search(source):
        events.update(name for name in _STRING_LITERAL.findall(source) if name in _KNOWN_EVENTS)
    return events


def test_each_new_panel_subscribes_to_expected_typed_events() -> None:
    panels_dir = EXTENSION_SRC / "panels"
    for filename, expected in PANEL_SUBSCRIPTIONS.items():
        path = panels_dir / filename
        assert path.exists(), f"Missing typed-subscription panel: {filename}"
        source = path.read_text(encoding="utf-8")
        subs = _subscribed_events(source)
        unknown = set(_SUBSCRIBE_PATTERN.findall(source)) - _KNOWN_EVENTS
        assert not unknown, (
            f"{filename} subscribes to events the typed registry does not "
            f"know about: {unknown}. Either add them to "
            f"`OpenPhysicsEventPayloads` or fix the panel."
        )
        missing = expected - subs
        assert not missing, (
            f"{filename} is missing required typed-event subscriptions "
            f"per daemon-api-contract.md §SSE: {missing}. Each subscription "
            f"makes the panel reload when the daemon bumps the matching "
            f"revision counter."
        )


def test_every_expected_panel_event_has_a_typed_payload_entry() -> None:
    """Every event name a typed-subscription panel is expected to subscribe to
    (per ``PANEL_SUBSCRIPTIONS``) must have a corresponding payload entry
    in the ``OpenPhysicsEventPayloads`` discriminated union in
    ``api/typedEvents.ts``. This guarantees the typed registry declares a
    payload shape for each expected event, so the SSE dispatcher always
    has a typed payload to deliver."""
    typed_events_source = (EXTENSION_SRC / "api" / "typedEvents.ts").read_text(encoding="utf-8")
    for expected in PANEL_SUBSCRIPTIONS.values():
        for event in expected:
            assert f"{event}:" in typed_events_source, (
                f"Event '{event}' is referenced by a typed-subscription panel but "
                f"is missing from the OpenPhysicsEventPayloads discriminated "
                f"union in api/typedEvents.ts."
            )
