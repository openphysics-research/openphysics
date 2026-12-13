"""CLI/daemon parity contract (architecture.md §Headless CLI topology, Layer 3).

The headless CLI reaches every daemon route by construction through
``openphysics call`` (Layer 1), so parity is structural. This test gives that
teeth: it asserts the coverage manifest in ``openphysics.cli_coverage``
partitions the *live* daemon route set with no stragglers — a new daemon route
must be consciously classified (hook / non-CLI / already-covered / a Layer-2
group / left call-only) rather than silently slipping the headless surface.

It also reports, as bookkeeping, which human-facing routes still lack a Layer-2
subcommand — the documented Layer-2 coverage, mechanically derived.
"""

from __future__ import annotations

import inspect
import re

from openphysics import cli_coverage
from openphysics.daemon import create_app

# FastAPI auto-registers these; they are not part of the OpenPhysics surface.
_FRAMEWORK_PATHS = frozenset(
    {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
)


def _daemon_emitted_events() -> set[str]:
    """SSE event names the daemon actually emits — the ``_sse("name", …)`` literals
    in ``daemon.py``. (Not the documented taxonomy, several names of which have no
    emitter.) Accepts single/double quotes and any identifier so a real emitter is
    never silently missed by the extractor."""
    from openphysics import daemon as daemon_module

    source = inspect.getsource(daemon_module)
    return set(re.findall(r"""_sse\(\s*['"](\w+)['"]""", source))


def _daemon_route_paths(tmp_path) -> set[str]:
    project_root = tmp_path / "cli-parity-project"
    project_root.mkdir()
    app = create_app(str(project_root))
    return {
        route.path
        for route in app.routes
        if getattr(route, "methods", None)
        and route.path not in _FRAMEWORK_PATHS
    }


def test_coverage_manifest_paths_exist_on_the_daemon(tmp_path) -> None:
    """Every path the manifest names must be a real daemon route."""
    live = _daemon_route_paths(tmp_path)
    stale = sorted(cli_coverage.classified_routes() - live)
    assert not stale, (
        "cli_coverage names routes the daemon no longer exposes "
        "(remove or rename): " + ", ".join(stale)
    )


# Manifest group name → the CLI module whose `_route` wires that group.
_GROUP_MODULE = {
    "target": "cli_targets",
    "settings": "cli_settings",
    "guidance": "cli_guidance",
    "graph": "cli_graph",
    "node": "cli_node",
    "dashboard": "cli_status",
    "project": "cli_wizard",
    "share": "cli_share",
}


def _route_path_literals(source: str) -> list[str]:
    """Path strings a group's source passes to the daemon — string and f-string
    literals that start with ``/``. Each ``{…}`` interpolation (an f-string expr or
    a daemon-template param) becomes a ``*`` wildcard so a built path like
    ``f"/reports/{args.kind}"`` matches the concrete manifest route."""
    out: list[str] = []
    for raw in re.findall(r'f?"(/[^"]*)"', source):
        out.append(re.sub(r"\{[^}]+\}", "*", raw))
    return out


def test_manifest_l2_routes_are_actually_wired_in_the_group_source() -> None:
    """Each manifested L2 route must be a path the group's source actually builds.

    Closes the manifest-drifts-from-code gap: the partition test trusts the
    manifest against the daemon, but nothing otherwise checks the manifest against
    the CLI code. A manifest route that no group wires (a typo, or a dropped
    subcommand whose entry was left behind) fails here. Both sides are normalized
    to a ``*``-wildcard template: a daemon param (``{target_id}``) and a source
    f-string interpolation (``{args.id}`` / ``{args.kind}``) both collapse to ``*``.
    """
    import importlib

    for group, routes in cli_coverage.L2_GROUPS.items():
        module = _GROUP_MODULE.get(group)
        assert module, f"no module mapped for L2 group {group!r}"
        source = inspect.getsource(importlib.import_module(f"openphysics.{module}"))
        # A built source path may interpolate a segment the manifest spells out
        # concretely (``f"/reports/{args.kind}"`` ↔ ``/reports/assumptions``). Match
        # each manifest route against the built paths as regexes: a built ``*`` or a
        # manifest ``{param}`` matches any single non-``/`` segment.
        built_patterns = [
            "^" + p.replace("*", "[^/]+") + "$" for p in _route_path_literals(source)
        ]
        for route in routes:
            target = re.sub(r"\{[^}]+\}", "PARAM", route)
            wired = any(re.match(pat, target) for pat in built_patterns)
            assert wired, (
                f"manifest route {route} (group {group}) is not wired in "
                f"openphysics.{module}._route — built paths: "
                f"{sorted(set(_route_path_literals(source)))}"
            )


def test_l2_groups_are_disjoint(tmp_path) -> None:
    """No daemon route is claimed by two Layer-2 groups."""
    seen: dict[str, str] = {}
    for group, routes in cli_coverage.L2_GROUPS.items():
        for route in routes:
            assert route not in seen, (
                f"route {route} claimed by both {seen[route]} and {group}"
            )
            seen[route] = group


def test_partition_is_total(tmp_path) -> None:
    """Every live daemon route is classified into exactly one bucket.

    This is the teeth behind the parity claim: a newly-added daemon route that is
    not assigned to a bucket (hook / non-CLI / already-covered / a Layer-2 group /
    the explicit CALL_ONLY set) fails here, forcing a conscious classification
    rather than silently slipping the headless surface. `CALL_ONLY` is deliberate,
    not a residual — leaving a route call-only is a choice recorded in the
    manifest.
    """
    live = _daemon_route_paths(tmp_path)
    unclassified = sorted(live - cli_coverage.classified_routes())
    assert not unclassified, (
        "these daemon routes are not classified in cli_coverage — assign each to a "
        "bucket (hook / non-CLI / already-covered / an L2 group / CALL_ONLY): "
        + ", ".join(unclassified)
    )


def test_buckets_are_disjoint(tmp_path) -> None:
    """No route is in two top-level buckets (each route classified exactly once)."""
    buckets = {
        "HOOK_ROUTES": cli_coverage.HOOK_ROUTES,
        "NON_CLI_ROUTES": cli_coverage.NON_CLI_ROUTES,
        "ALREADY_COVERED": cli_coverage.ALREADY_COVERED,
        "L2": cli_coverage.covered_l2_routes(),
        "CALL_ONLY": cli_coverage.CALL_ONLY,
    }
    seen: dict[str, str] = {}
    for name, routes in buckets.items():
        for route in routes:
            assert route not in seen, (
                f"route {route} is in both {seen[route]} and {name}"
            )
            seen[route] = name


def test_hook_routes_are_not_given_l2_sugar(tmp_path) -> None:
    """A hook (non-human) route must never gain a Layer-2 subcommand."""
    overlap = cli_coverage.HOOK_ROUTES & cli_coverage.covered_l2_routes()
    assert not overlap, (
        "hook routes are not a human surface and must not have Layer-2 sugar: "
        + ", ".join(sorted(overlap))
    )


def _cli_invoked_formatter_names() -> set[str]:
    """Every ``formatting.format_*`` the CLI group modules invoke."""
    import importlib

    names: set[str] = set()
    for mod in (
        "cli_targets", "cli_settings", "cli_guidance",
        "cli_graph", "cli_node", "cli_status", "cli_wizard", "cli_share",
    ):
        source = inspect.getsource(importlib.import_module(f"openphysics.{mod}"))
        names |= set(re.findall(r"formatting\.(format_\w+)", source))
    return names


def test_cli_invoked_formatters_declare_a_human_or_both_audience() -> None:
    """Every formatter the CLI renders through must be ``Audience: human`` or
    ``both`` — never an agent-only formatter (which would mis-render the daemon's
    JSON). This makes the dual-use safety convention test-enforced for the set
    that actually matters: a formatter wired into the CLI without the right
    audience tag fails here.
    """
    import openphysics.formatting as formatting

    bad: list[str] = []
    for name in sorted(_cli_invoked_formatter_names()):
        fn = getattr(formatting, name, None)
        doc = (inspect.getdoc(fn) or "") if fn else ""
        if "Audience: human" not in doc and "Audience: both" not in doc:
            bad.append(name)
    assert not bad, (
        "these CLI-invoked formatters lack an `Audience: human`/`both` docstring "
        "tag (or do not exist): " + ", ".join(bad)
    )


def test_watch_channels_are_really_emitted_by_the_daemon() -> None:
    """Every ``--watch`` channel name must be an event the daemon actually emits.

    Guards the phantom-event class of bug (a watch keyed on a documented-but-
    never-emitted name like ``sessions_changed`` would never fire).
    """
    from openphysics.cli_status import _WATCH_CHANNELS

    emitted = _daemon_emitted_events()
    assert emitted, "could not extract any _sse(...) event names from daemon.py"
    referenced = {event for events in _WATCH_CHANNELS.values() for event in events}
    # `state_changed` is the coarse fallback the watch loop also honors directly.
    phantom = sorted(referenced - emitted - {"state_changed"})
    assert not phantom, (
        "these CLI watch channels are not emitted by the daemon (phantom events): "
        + ", ".join(phantom)
    )
