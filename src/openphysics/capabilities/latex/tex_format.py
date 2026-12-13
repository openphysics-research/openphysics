"""Which TeX format a source file is written in.

One decision function, shared by everything that has to pick a format-specific
mechanism: `compile_latex` in this package picks an engine from it, and the
literature resolver picks an equation-indexing fallback from it. Both would
otherwise re-derive the same answer from the same bytes with two different sets
of evidence.

The classification is textual and never executes the source. It is not
persisted: the source bytes are the only input, so recomputing costs one read
and cannot go stale against a re-fetched e-print.
"""

from __future__ import annotations

import re


LATEX = "latex"
PLAIN_TEX = "plain_tex"
UNKNOWN = "unknown"

# A `%` that is not itself escaped opens a comment running to end of line. The
# line itself is preserved so callers that count lines over the stripped text
# (the equation scanner does) keep original-source line numbers.
_COMMENT_RE = re.compile(r"(?<!\\)%.*")

# LaTeX evidence. `\documentstyle` is LaTeX 2.09 — an old but genuine LaTeX
# document, routed to the LaTeX path deliberately.
_LATEX_EVIDENCE = (
    re.compile(r"\\documentclass\b"),
    re.compile(r"\\documentstyle\b"),
    re.compile(r"\\begin\s*\{document\}"),
)

# Plain-TeX evidence: format-level primitives and the two macro packages whose
# papers this exists for. `\eqn\<name>` is harvmac/phyzzx's numbered-display
# macro; the bare `\eqno`/`\leqno` are TeX's own display-number primitives,
# which LaTeX papers do not write by hand.
_PLAIN_EVIDENCE = (
    re.compile(r"\\magnification\b"),
    re.compile(r"\\bye\b"),
    re.compile(r"\\input\s+harvmac\b"),
    re.compile(r"\\input\s+phyzzx\b"),
    re.compile(r"\\l?eqno\b"),
    re.compile(r"\\newsec\b"),
    re.compile(r"\\eqn\\[A-Za-z@]"),
)


def strip_comments(text: str) -> str:
    """Drop unescaped-`%` comment tails, preserving every newline."""
    return _COMMENT_RE.sub("", text)


def classify_source(text: str) -> str:
    """``"latex"``, ``"plain_tex"``, or ``"unknown"`` for one TeX source's text.

    Any LaTeX evidence wins outright: a document carrying `\\documentclass` is a
    LaTeX document whatever else it also contains, and the existing LaTeX
    machinery is the one that handles it. Only in the absence of LaTeX evidence
    does plain-TeX evidence decide. Neither is ``unknown`` — a caller that
    cannot pick a mechanism says so rather than guessing.

    A package-load is not a numbering idiom: a paper that `\\input harvmac`s but
    numbers its displays with literal `\\eqno` classifies the same as one using
    `\\eqn`, because the adapters recognize every site kind in source order and
    do not need the two told apart.
    """
    stripped = strip_comments(text)
    if any(pattern.search(stripped) for pattern in _LATEX_EVIDENCE):
        return LATEX
    if any(pattern.search(stripped) for pattern in _PLAIN_EVIDENCE):
        return PLAIN_TEX
    return UNKNOWN
