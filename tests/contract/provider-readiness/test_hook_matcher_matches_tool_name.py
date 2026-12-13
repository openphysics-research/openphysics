"""Contract test: the Layer-1 hook matchers must match the wire form
that the Claude Code tool-allowlist generator emits.

The canonical form is ``mcp__openphysics__<safe_tool>`` where
``<safe_tool>`` is the canonical MCP tool id with ``.`` replaced by
``_`` (Anthropic's tool-name regex bans dots), e.g.
``comm.write_report`` → ``mcp__openphysics__comm_write_report``. Both
Claude Code and Codex adapters share this form per ``portability.md``'s
capability matrix; the same matcher constants live in
``adapters/claude_code.py`` and ``adapters/codex.py``.
"""

from __future__ import annotations

import re

import pytest

from openphysics.adapters.claude_code import _PRE_TOOL_USE_MATCHER as _CC_PRE
from openphysics.adapters.codex import _PRE_TOOL_USE_MATCHER as _CX_PRE
from openphysics.mcp.server import build_registry
from openphysics.providers._attribution import (
    ATTRIBUTION_TOOL_IDS,
    CHANGE_NON_WRITE_TOOL_IDS,
    CHANGE_WRITE_TOOL_IDS,
)
from openphysics.providers.base import ToolCallObservation
from openphysics.providers.claude_code.adapter import _claude_mcp_tool_name


# The Layer-1 attribution tools (`hooks-and-scripts.md` §"v0.1 Hook Registry"):
# the single canonical list both provider matchers are built from
# (`providers/_attribution.py`). ``test_attribution_list_matches_registry`` pins
# it against the live registry so it can never drift from the set of tools that
# consume ``subagent_session_id``.
_LAYER1_TOOL_IDS: tuple[str, ...] = ATTRIBUTION_TOOL_IDS


def test_hook_matchers_cover_every_layer_1_tool_name() -> None:
    """For each Layer-1 tool id, the wire form the allowlist generator
    emits must match both adapters' hook matchers."""
    for tool_id in _LAYER1_TOOL_IDS:
        wire = _claude_mcp_tool_name(tool_id)
        assert re.match(_CC_PRE, wire), (
            f"Claude Code matcher {_CC_PRE!r} does not match wire form "
            f"{wire!r} for canonical tool {tool_id!r}. Hook would never fire."
        )
        assert re.match(_CX_PRE, wire), (
            f"Codex matcher {_CX_PRE!r} does not match wire form "
            f"{wire!r} for canonical tool {tool_id!r}. Hook would never fire."
        )


def test_attribution_list_matches_registry() -> None:
    """``ATTRIBUTION_TOOL_IDS`` must equal the set of MCP tools that actually
    declare a ``subagent_session_id`` param.

    Both provider matchers derive from this one list, so this is the guard that
    stops them drifting: a new tool that consumes the injected id (or the removal
    of one) fails here until the canonical list is updated — which then
    auto-updates both matchers and the coverage test above. Deriving the
    expectation from the live registry via ``inspect.Signature.parameters`` makes
    the registry the source of truth (same idiom as
    ``mcp-write-signatures-no-session-id``). This test would fail while
    ``graph.store_prenode`` was missing from the list — the exact drift that left
    every smoke-test prenode unattributed.
    """
    registry_derived = {
        tool_id
        for tool_id, (metadata, _handler) in build_registry().items()
        if "subagent_session_id" in metadata.signature.parameters
    }
    assert set(ATTRIBUTION_TOOL_IDS) == registry_derived, (
        "ATTRIBUTION_TOOL_IDS (providers/_attribution.py) must list exactly the "
        "tools that declare a subagent_session_id param; drift breaks Layer-1 "
        f"attribution. canonical={sorted(ATTRIBUTION_TOOL_IDS)!r}, "
        f"registry={sorted(registry_derived)!r}."
    )


def test_every_registered_tool_is_classified_write_or_not() -> None:
    """The two change-attribution lists must partition the registry.

    ``providers/_attribution.py`` imports nothing from ``openphysics.mcp`` (the
    provider hook-settings modules load it at import time, and pulling the
    registry in would reintroduce the documented ``providers ↔ mcp.server``
    cycle), so both lists are hand-authored and the cross-check lives here. A
    newly registered tool fails this test until someone reads its handler down
    to the store method it reaches and says which list it belongs in — the
    classification cannot be inferred from the registry's own
    ``classification``, which is by domain and mixes reads with writes.
    """
    registry = set(build_registry())
    write = set(CHANGE_WRITE_TOOL_IDS)
    non_write = set(CHANGE_NON_WRITE_TOOL_IDS)

    assert len(write) == len(CHANGE_WRITE_TOOL_IDS), "duplicate id in the write list"
    assert len(non_write) == len(CHANGE_NON_WRITE_TOOL_IDS), (
        "duplicate id in the non-write list"
    )
    assert not write & non_write, (
        "a tool is either a change_log writer or it is not: "
        f"{sorted(write & non_write)!r} appears in both lists."
    )
    assert write | non_write == registry, (
        "CHANGE_WRITE_TOOL_IDS + CHANGE_NON_WRITE_TOOL_IDS must cover exactly "
        "the registered tools; classify the new ones by reading their handlers. "
        f"unclassified={sorted(registry - write - non_write)!r}, "
        f"stale={sorted((write | non_write) - registry)!r}."
    )


def test_double_underscore_dot_substitution_does_not_match() -> None:
    """Negative case: the old ``__``-for-dot wire form is NOT
    what real harnesses produce; the matcher must NOT accept it.

    For every Layer-1 tool the legacy form is the canonical id with ``.``
    replaced by ``__`` (double underscore), e.g.
    ``comm.write_report`` → ``mcp__openphysics__comm__write_report``. That
    is the actual regression this test guards against, so each matcher must
    reject the legacy form of every real Layer-1 tool — not a fictional one.
    """
    for tool_id in _LAYER1_TOOL_IDS:
        legacy_wrong_form = "mcp__openphysics__" + tool_id.replace(".", "__")
        # The contract is full-match via re.fullmatch (Codex matchers are
        # anchored); Claude Code's unanchored alternation is probed with
        # re.match like the positive test above.
        assert not re.fullmatch(_CX_PRE, legacy_wrong_form), (
            f"Codex matcher {_CX_PRE!r} accepts the legacy double-underscore "
            f"form {legacy_wrong_form!r} for canonical tool {tool_id!r}; the "
            "matcher has regressed to the legacy wire form no harness emits."
        )
        assert not re.match(_CC_PRE, legacy_wrong_form), (
            f"Claude Code matcher {_CC_PRE!r} accepts the legacy "
            f"double-underscore form {legacy_wrong_form!r} for canonical tool "
            f"{tool_id!r}; the matcher has regressed to the legacy wire form "
            "no harness emits."
        )


def test_wire_form_satisfies_anthropic_tool_name_regex() -> None:
    """The wire form must satisfy Anthropic's tool-name regex
    ``^[a-zA-Z0-9_-]{1,128}$`` so Claude Code can actually expose it to
    the model. This is the structural reason dots get flattened.
    """
    anthropic_pattern = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
    for tool_id in _LAYER1_TOOL_IDS:
        wire = _claude_mcp_tool_name(tool_id)
        assert anthropic_pattern.fullmatch(wire), (
            f"Wire form {wire!r} for canonical tool {tool_id!r} does not "
            "satisfy Anthropic's tool-name regex."
        )


def test_transcript_matcher_recognizes_wire_form_for_every_registered_tool() -> None:
    """``ToolCallObservation.matches_tool_id`` (the transcript attribution
    matcher) must recognize the exact wire form the Claude Code allowlist
    generator emits, for every registered dotted tool id.

    This pins the matcher against the live registry: an MCP-id rename that
    misses ``providers/base.py`` would break Layer-1 attribution silently
    (the watcher would find no matching calls and no-op). Iterating the whole
    registry — not just the Layer-1 trio — guards the parameterized matcher
    used for any ``tool_id`` row.
    """
    dotted = [tool_id for tool_id in build_registry() if "." in tool_id]
    assert dotted, "expected the MCP registry to contain dotted tool ids"
    for tool_id in dotted:
        wire = _claude_mcp_tool_name(tool_id)
        call = ToolCallObservation(call_id="c", name=wire, arguments=None)
        assert call.matches_tool_id(tool_id), (
            f"transcript matcher failed to recognize wire form {wire!r} as "
            f"canonical tool {tool_id!r}; Layer-1 attribution would silently "
            "no-op after this rename."
        )
        # And the canonical (non-wire) form must also match.
        canonical_call = ToolCallObservation(call_id="c", name=tool_id, arguments=None)
        assert canonical_call.matches_tool_id(tool_id)


def test_transcript_matcher_recognizes_opencode_wire_form() -> None:
    """The same matcher must recognize OpenCode's wire form, which carries a
    single separator and no ``mcp`` prefix.

    OpenCode names an MCP tool ``sanitize(<server>)_sanitize(<tool>)``, so
    ``comm.get_brief`` reaches the model — and the transcript — as
    ``openphysics_comm_get_brief``. Without this arm every OpenCode Layer-1
    report row would verify as ``unobserved``: the watcher's assumption check
    looks the firing call up through ``matches_tool_id``.
    """
    from openphysics.providers.opencode.render import opencode_tool_name

    dotted = [tool_id for tool_id in build_registry() if "." in tool_id]
    assert dotted, "expected the MCP registry to contain dotted tool ids"
    for tool_id in dotted:
        wire = opencode_tool_name(tool_id)
        assert "__" not in wire, (
            f"OpenCode wire form {wire!r} unexpectedly carries the double "
            "separator; this test would then prove nothing."
        )
        call = ToolCallObservation(call_id="c", name=wire, arguments=None)
        assert call.matches_tool_id(tool_id), (
            f"transcript matcher failed to recognize OpenCode wire form {wire!r} "
            f"as canonical tool {tool_id!r}; Layer-1 attribution would silently "
            "no-op for every OpenCode session."
        )


@pytest.mark.parametrize(
    "foreign",
    [
        # A second MCP server sanitized to `extra_comm`, carrying a `get_brief`
        # tool: OpenCode surfaces it as `<server>_<tool>`, which ends in
        # `_comm_get_brief` without being this project's call at all.
        "extra_comm_get_brief",
        "foo_comm_get_brief",
        # A server whose name merely starts with ours.
        "openphysics_x_comm_get_brief",
        # ... and one that merely ends with ours.
        "not_openphysics_comm_get_brief",
    ],
)
def test_transcript_matcher_rejects_a_foreign_server_wire_name(foreign: str) -> None:
    """The OpenCode arm must test the whole name, not its suffix.

    A suffix test carries no namespace, so a third-party server's tool would be
    credited as an OpenPhysics call in the Layer-1 assumption check
    (`transcripts.py` `check_attribution_assumptions`) — no exception, no log
    line, just a wrong verdict.
    """
    call = ToolCallObservation(call_id="c", name=foreign, arguments=None)

    assert not call.matches_tool_id("comm.get_brief")


@pytest.mark.parametrize(
    "foreign",
    [
        # The issue's own case: a foreign server whose flattened tool name ends
        # in ours. Anchored on the whole wire name, it no longer matches.
        "extra__comm_get_brief",
        "mcp__extra__comm_get_brief",
        # A server whose name merely starts with, or ends with, ours.
        "mcp__openphysics_x__comm_get_brief",
        "mcp__not_openphysics__comm_get_brief",
    ],
)
def test_transcript_matcher_rejects_a_foreign_double_underscore_wire_name(
    foreign: str,
) -> None:
    """The double-underscore arm must test the whole name, as the OpenCode arm
    beside it does.

    Its two consumers — the core watcher's Layer-1 lookup and the
    change-attribution matcher — have only ever seen this project's own server,
    so a suffix match was harmless in practice and wrong in principle: a
    foreign server's call would be credited as an OpenPhysics one.
    """
    call = ToolCallObservation(call_id="c", name=foreign, arguments=None)

    assert not call.matches_tool_id("comm.get_brief")


def test_transcript_matcher_does_not_confuse_two_registry_tools() -> None:
    """Widening the matcher to a single separator must not make one tool id
    match another's wire form."""
    from openphysics.providers.opencode.render import opencode_tool_name

    dotted = [tool_id for tool_id in build_registry() if "." in tool_id]
    for tool_id in dotted:
        call = ToolCallObservation(
            call_id="c", name=opencode_tool_name(tool_id), arguments=None
        )
        matched = [other for other in dotted if call.matches_tool_id(other)]
        assert matched == [tool_id], (
            f"OpenCode wire form for {tool_id!r} also matched {matched!r}; "
            "attribution would credit the wrong tool."
        )
