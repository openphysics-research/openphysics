"""YAML frontmatter scalar quoting, shared by the harness adapters.

Every adapter that renders a discoverable artifact writes YAML frontmatter, and
the values it writes are user-authored free text: a role's
``delegation_summary``, a staffing ``model`` string, a capability's
``skill_summary``. A scalar emitted plain when it is not safe to is not a
cosmetic defect — the harness's loader either reads back a different type, or
fails to parse the block and falls back to *no* frontmatter, which drops the
role scoping the block existed to carry, silently.

So the rule here is an allowlist, not a denylist: a value is emitted plain only
when it is a plainly-safe token, and anything else is double-quoted and fully
escaped. A denylist of punctuation is the shape that keeps missing cases —
YAML's indicator set, its type resolution, and the differences between the 1.1
and 1.2 cores are all larger than any hand-kept list of characters.
"""

from __future__ import annotations

import re


# A plainly-safe scalar: opens with a letter or digit (so no indicator character
# and no leading space can start it), closes with a non-space (a trailing space
# is stripped on read, which would break the round trip), and in between carries
# only characters that mean nothing to YAML in a plain scalar. Everything that
# does mean something — ``:`` ``#`` ``,`` ``[`` ``]`` ``{`` ``}`` ``&`` ``*``
# ``!`` ``|`` ``>`` ``'`` ``"`` ``%`` ``@`` `` ` `` ``?`` ``-`` at the head, any
# quote, any control character — is outside the set and therefore quoted.
# Matched with ``fullmatch``: ``re``'s ``$`` also matches just before a single
# trailing newline, which would let ``"true\n"`` through as a plain scalar and
# read back as a boolean — and would silently drop the newline off any value
# authored as a one-line YAML block literal.
_SAFE_PLAIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._\-/()]*[A-Za-z0-9._\-/()])?")

# Tokens the allowlist above admits but a loader resolves to something other
# than a string. Words first — the union of what js-yaml and PyYAML resolve as
# YAML 1.1 booleans and nulls, since the two disagree and the union is the safe
# refusal — then the numeric and timestamp forms.
_NON_STRING_WORDS = frozenset(
    {
        "y", "n", "yes", "no", "on", "off", "true", "false",
        "null", "nil", "none", "nan", "inf", "infinity",
    }
)

# Only forms the allowlist above can actually admit are listed, so the pattern
# says what it does: every value reaching it opens with a letter or digit and
# carries no ``:`` or ``+``, which rules out signed numbers, the leading-dot
# floats, and the sexagesimal and time-of-day forms. Those are still quoted —
# by failing the allowlist, not by matching here.
_NON_STRING_PATTERN = re.compile(
    r"""(?:
          [0-9][0-9_]*                                  # 123, 1_000, 017
        | [0-9][0-9_]*\.[0-9_]*(?:[eE]-?[0-9]+)?        # 1.5, 1., 1.5e-3
        | [0-9][0-9_]*[eE]-?[0-9]+                      # 1e3, 1e-3
        | 0[xX][0-9a-fA-F_]+                            # 0x1f
        | 0[bB][01_]+                                   # 0b1011
        | [0-9]{4}-[0-9]{1,2}-[0-9]{1,2}                # 2026-09-02
        )""",
    re.VERBOSE,
)


# Control characters have no literal representation inside a double-quoted
# scalar; the three with a named escape get it, the rest — the C0 range, DEL,
# and the C1 range, which a stricter loader than the pinned one rejects outright
# and which folds NEL (``\x85``) into a space — go out as ``\xNN``.
_NAMED_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def yaml_scalar(value: str) -> str:
    """Render ``value`` as a YAML scalar that reads back as this exact string.

    Plain when the value is a plainly-safe token, double-quoted and escaped
    otherwise. Used for frontmatter values and for mapping keys.
    """
    if _SAFE_PLAIN.fullmatch(value) and not _resolves_to_non_string(value):
        return value
    return _double_quoted(value)


def _resolves_to_non_string(value: str) -> bool:
    """True when a loader would read this plain token as a non-string."""
    return value.lower() in _NON_STRING_WORDS or bool(
        _NON_STRING_PATTERN.fullmatch(value)
    )


def _double_quoted(value: str) -> str:
    out = ['"']
    for char in value:
        escape = _NAMED_ESCAPES.get(char)
        if escape is not None:
            out.append(escape)
        elif char < " " or "\x7f" <= char <= "\x9f":
            out.append(f"\\x{ord(char):02x}")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)
