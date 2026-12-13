"""The shared frontmatter quoter, against a YAML parser.

Every adapter that renders a discoverable artifact writes YAML frontmatter whose
values are user-authored free text — a role's ``delegation_summary``, a staffing
``model`` string, a capability's ``skill_summary``. The consequence of emitting
one of those plain when it is not safe to is not cosmetic: the harness's loader
reads back a different type, or fails on the block and falls back to no
frontmatter at all, taking the role scoping the block carried with it.

So the property under test is a round trip, not a spelling: whatever goes in
must come back out as an equal ``str``. The quoter is shared by every adapter, which is
why it is tested here once rather than per adapter; the Claude Code render
sites are driven from here too, at the end of this file.
"""

from __future__ import annotations

import pytest
import yaml

from openphysics.providers._frontmatter import yaml_scalar


# Grouped by what makes each one dangerous, so a failure names the class.
_LEADING_INDICATORS = (
    "`backtick", "!tag", "%directive", "@reserved", "|block", ">fold",
    "? question", "- leading item", "*anchor", "&anchor", "[list]", "{map}",
    '"dquoted"', "'squoted'", "#hash", ",comma", ":colon",
)
_TYPE_LOOKALIKES = (
    "true", "True", "TRUE", "false", "yes", "no", "on", "off", "y", "n",
    "null", "Null", "NULL", "~", "nil", "none", "NaN",
    "123", "-7", "+7", "1.5", "1e3", "1E3", "0x1F", "0b101", "1_000",
    ".5", "1:30", "2026-09-02", "2026-9-2",
)

# Tokens that look numeric and are not: both js-yaml 3.15.2 (the pinned
# consumer) and PyYAML read every one of these back as a string, so the only
# property asserted for them is the round trip — whether the quoter happens to
# quote one is its own business.
_NUMERIC_NEAR_MISSES = ("0o17", "0O17", "0X1f", "0b", "0o", "1.5.5", "9999-99-99")
_STRUCTURE_BREAKERS = (
    "line\nbreak", "carriage\rreturn", "tab\there", "trailing space ",
    " leading space", "", "a: b", "x #comment", "ctrl\x01char", "del\x7fchar",
    "c1\x85char", "c1\x90char", "c1\x9fchar",
)

# A one-line YAML block literal (``key: |`` with the default clip chomping) keeps
# exactly one trailing newline, so an ordinary authoring style delivers these.
# They are their own group because a regex anchored with ``$`` rather than
# ``\Z`` admits them — ``re``'s ``$`` also matches just before a single trailing
# newline — which both loses the newline and, for a magic word, resolves the
# value to a bool or a null.
_TRAILING_NEWLINE = (
    ("Delegate when needed\n", "safe text"),
    ("Z\n", "one safe character"),
    ("123\n", "a number"),
    ("2026-09-02\n", "a date"),
    ("safe text\r\n", "a CRLF line ending"),
    ("safe text\n\n", "two trailing newlines"),
) + tuple((f"{word}\n", f"the magic word {word!r}") for word in sorted(
    ("y", "n", "yes", "no", "on", "off", "true", "false",
     "null", "nil", "none", "nan", "inf", "infinity")
))

_TRAILING_NEWLINE_VALUES = tuple(value for value, _why in _TRAILING_NEWLINE)
_ORDINARY = (
    "Delegate when a bounded derivation is needed",
    "openrouter/openai/gpt-5.6-luna",
    "openphysics-wizard",
    "Version 2.0 (beta)",
    "sonnet",
    "openphysics_comm_get_brief",
)

ADVERSARIAL = (
    _LEADING_INDICATORS + _TYPE_LOOKALIKES + _STRUCTURE_BREAKERS
    + _TRAILING_NEWLINE_VALUES + _NUMERIC_NEAR_MISSES
)


def _round_trip(value: str):
    """Parse the value back out of a one-entry mapping, as a loader would."""
    return yaml.safe_load(f"key: {yaml_scalar(value)}\n")["key"]


@pytest.mark.parametrize("value", ADVERSARIAL + _ORDINARY)
def test_every_scalar_reads_back_as_the_string_that_went_in(value: str) -> None:
    parsed = _round_trip(value)
    assert isinstance(parsed, str), f"{value!r} parsed as {type(parsed).__name__}"
    assert parsed == value


@pytest.mark.parametrize("value", ADVERSARIAL)
def test_an_adversarial_scalar_cannot_swallow_the_following_key(value: str) -> None:
    """A value that ends its entry early would absorb whatever follows it —
    which in an agent definition is the permission ruleset."""
    document = yaml.safe_load(f"first: {yaml_scalar(value)}\nsecond: kept\n")
    assert document["first"] == value
    assert document["second"] == "kept"


@pytest.mark.parametrize("value", _ORDINARY)
def test_ordinary_values_stay_plain(value: str) -> None:
    """An allowlist that quoted everything would pass the round trip and make
    every rendered file unreadable; the emitted form matters too."""
    assert yaml_scalar(value) == value


@pytest.mark.parametrize("value", _LEADING_INDICATORS + _TYPE_LOOKALIKES)
def test_an_unsafe_value_is_double_quoted(value: str) -> None:
    assert yaml_scalar(value).startswith('"')


@pytest.mark.parametrize("value,why", _TRAILING_NEWLINE, ids=lambda v: repr(v)[:24])
def test_a_trailing_newline_never_rides_out_on_a_plain_scalar(value: str, why: str) -> None:
    """``re``'s ``$`` matches before a single trailing newline, so an allowlist
    anchored with it admits one — losing the newline, and reading a magic word
    back as a bool or a null."""
    assert yaml_scalar(value).startswith('"'), why
    parsed = _round_trip(value)
    assert isinstance(parsed, str) and parsed == value


def test_a_mapping_key_gets_the_same_treatment() -> None:
    """Keys run through the same function: the OpenPhysics permission glob is
    the one that needs it."""
    document = yaml.safe_load(f"{yaml_scalar('openphysics_*')}: deny\n")
    assert document == {"openphysics_*": "deny"}


# ---------------------------------------------------------------------------
# The Claude Code adapter's render sites, driven with YAML-sensitive probe
# values. Twelve values cover what the retired quoters read back wrong; the three
# ordinary values below stand for the rest of the fifteen it measured, and
# hold the sites to staying readable as well as correct.
_ADAPTER_PROBES = (
    "true", "yes", "123", "on", "null", "0x1f",
    "[a]", "&anch", "- x", "*ref", "@x", "`x",
    "sonnet", "claude-opus-4-7", "openphysics-literature",
)


def _capability_frontmatter(**kwargs) -> dict:
    from openphysics.providers.claude_code.adapter import _format_capability_skill_md

    rendered = _format_capability_skill_md(
        name=kwargs.get("name", "openphysics-literature"),
        description=kwargs.get("description", "Read papers."),
        body="Body.",
        allowed_tools=kwargs.get("allowed_tools", ()),
    )
    return yaml.safe_load(rendered.split("---\n", 1)[1].split("\n---", 1)[0])


def _agent_frontmatter(**kwargs) -> dict:
    from types import SimpleNamespace

    from openphysics.providers.claude_code.adapter import _build_agent_frontmatter

    bundle = SimpleNamespace(
        bundle_id="staff.calculator",
        roles=("calculator",),
        role_id="calculator",
        member_name="openphysics-calculator",
        member_model=kwargs.get("model"),
        member_effort=kwargs.get("effort"),
        composed_tool_ids=(),
        preload_capability_ids=(),
        body="Calculator body.",
    )
    rendered = _build_agent_frontmatter(bundle)
    return yaml.safe_load(rendered.split("---\n", 1)[1].split("\n---", 1)[0])


@pytest.mark.parametrize("value", _ADAPTER_PROBES)
def test_a_capability_skills_frontmatter_reads_back_what_it_was_given(value: str) -> None:
    """`name`, `description` and every `allowed-tools` entry: a value that
    resolves to another type or breaks the block costs the whole frontmatter,
    and with it the skill's discoverability."""
    parsed = _capability_frontmatter(
        name=value, description=value, allowed_tools=(value, "mcp__openphysics__lit_list_papers")
    )
    assert parsed["name"] == value
    assert parsed["description"] == value
    assert parsed["allowed-tools"] == [value, "mcp__openphysics__lit_list_papers"]


@pytest.mark.parametrize("value", _ADAPTER_PROBES)
def test_an_agent_definitions_model_and_effort_read_back_as_typed(value: str) -> None:
    """Both are reachable from the staffing panel's free-text entry, and the
    permission ruleset sits below them in the same block."""
    parsed = _agent_frontmatter(model=value, effort=value)
    assert parsed["model"] == value
    assert parsed["effort"] == value
    assert parsed["tools"] and parsed["color"]


def test_an_ordinary_staffing_value_still_renders_plain() -> None:
    from openphysics.providers.claude_code.adapter import _build_agent_frontmatter
    from types import SimpleNamespace

    rendered = _build_agent_frontmatter(SimpleNamespace(
        bundle_id="staff.calculator", roles=("calculator",), role_id="calculator",
        member_name="openphysics-calculator", member_model="sonnet", member_effort="high",
        composed_tool_ids=(), preload_capability_ids=(), body="Calculator body.",
    ))
    assert "model: sonnet" in rendered
    assert "effort: high" in rendered
