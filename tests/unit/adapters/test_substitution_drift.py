"""The upgrade guard's substitution-aware byte comparison.

``openphysics upgrade`` blocks when regeneration would overwrite a file whose
bytes differ from what the backend produces. A difference confined to the spans
a ``provides_substitutions`` token produces is host variance, not a user edit,
so the comparison reads a sentinel render as a template. These tests cover the
template itself: what it accepts, and every way it falls back to blocking.
"""

from __future__ import annotations

from openphysics.adapters.drift import (
    build_substitution_template,
    differs_only_in_substitutions,
    sentinel_for_token,
)


VERSION = sentinel_for_token("mathematica:version").encode()
LIBRARIES = sentinel_for_token("mathematica:libraries").encode()
SENTINELS = [VERSION, LIBRARIES]


def test_the_sentinel_is_ascii_and_free_of_yaml_quoting_triggers() -> None:
    """A sentinel standing in for a value inside a SKILL.md ``description:``
    must not itself change the frontmatter's quoting — otherwise the template
    would describe a document the writer never produces."""
    sentinel = sentinel_for_token("mathematica:version")
    assert sentinel.isascii()
    assert sentinel == sentinel.strip()
    assert not any(ch in sentinel for ch in (":", "#", '"', "'", "\n", "\\"))
    assert sentinel != sentinel_for_token("mathematica:libraries")


def test_a_template_matches_two_different_instantiations() -> None:
    template = b"description: Mathematica " + VERSION + b" for algebra.\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"description: Mathematica 14.1.0 for algebra.\n",
        after=b"description: Mathematica unavailable for algebra.\n",
    )


def test_an_edit_outside_a_substituted_span_still_blocks() -> None:
    template = b"description: Mathematica " + VERSION + b" for algebra.\n"
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"description: Mathematica 14.1.0 for algebra.\nUSER EDIT\n",
        after=b"description: Mathematica unavailable for algebra.\n",
    )


def test_regenerated_bytes_the_template_does_not_predict_block() -> None:
    """Fail closed on a surprise in the render itself — a substituted value
    that changes the surrounding frontmatter, say. Only ``after`` deviates
    here, and that is enough."""
    template = b"description: Mathematica " + VERSION + b"\n"
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"description: Mathematica 14.1.0\n",
        after=b'description: "Mathematica 14.1: beta"\n',
    )


def test_multiple_occurrences_of_one_token_each_take_their_own_value() -> None:
    template = b"# " + VERSION + b"\n\nRunning " + VERSION + b" now.\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"# 14.1.0\n\nRunning 14.1.0 now.\n",
        after=b"# unavailable\n\nRunning unavailable now.\n",
    )


def test_two_distinct_tokens_span_independently() -> None:
    template = b"v " + VERSION + b"\nlibs:\n" + LIBRARIES + b"\nend\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"v 14.1.0\nlibs:\n- alpha\n- beta\nend\n",
        after=b"v unavailable\nlibs:\n(none discovered)\nend\n",
    )
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"v 14.1.0\nlibs:\n- alpha\nEND\n",
        after=b"v unavailable\nlibs:\n(none)\nend\n",
    )


def test_a_span_may_absorb_an_empty_value() -> None:
    template = b"prefix" + VERSION + b"suffix"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"prefixsuffix",
        after=b"prefix14.1.0suffix",
    )


def test_a_file_with_no_sentinel_reduces_to_exact_equality() -> None:
    template = b"# Guide\n\nNo substitutions here.\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=template,
        after=template,
    )
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=template,
        after=b"# Guide\n\nNo substitutions here.\nUSER EDIT\n",
    )


def test_regex_metacharacters_in_the_literal_parts_are_matched_literally() -> None:
    template = b"a.c[*]+ " + VERSION + b" (x|y)\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"a.c[*]+ 14.1.0 (x|y)\n",
        after=b"a.c[*]+ unavailable (x|y)\n",
    )
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"abc[*]+ 14.1.0 (x|y)\n",
        after=b"a.c[*]+ unavailable (x|y)\n",
    )


def test_the_template_is_anchored_at_both_ends() -> None:
    template = build_substitution_template(b"head " + VERSION + b" tail", SENTINELS)
    assert template.fullmatch(b"head 14.1.0 tail")
    assert not template.fullmatch(b"leading head 14.1.0 tail")
    assert not template.fullmatch(b"head 14.1.0 tail trailing")


def test_a_multiline_value_stays_inside_its_span() -> None:
    """Library lists render as several lines, so a span has to cross newlines
    — and still not swallow the literal text that follows it."""
    template = b"libs:\n" + LIBRARIES + b"\n## Next\n"
    assert differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"libs:\n- alpha\n- beta\n## Next\n",
        after=b"libs:\n(none discovered)\n## Next\n",
    )
    assert not differs_only_in_substitutions(
        template_source=template,
        sentinels=SENTINELS,
        before=b"libs:\n- alpha\n- beta\n## Different\n",
        after=b"libs:\n(none discovered)\n## Next\n",
    )
