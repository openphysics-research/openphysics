"""The printed equation-number sequence, read off a paper's own PDF.

This is the independent half of the verification gate: it derives the printed
tag sequence from the compiled artifact, sharing nothing with the source
scanner but the paper itself. Agreement between two derivations with no common
machinery is what licenses caching a map.

pdfminer.six is used rather than the catalog's pypdf: recovering an equation tag
needs the *layout* — a tag is a short parenthesized run standing alone in its own
box at the margin — and pypdf's layout mode loses that on the dvips-era PDFs this
exists for.
"""

from __future__ import annotations

import os
import re
from bisect import bisect_left
from pathlib import Path


# A printed tag is a parenthesized run: an optional section part (a number or a
# single capital for an appendix), the equation number, and an optional
# sub-letter. Internal spaces are tolerated — the corpus prints `(D.3f )`.
_TAG_TEXT_RE = re.compile(r"\(\s*([0-9A-Za-z.]{1,8})\s*\)\s*$")
_TAG_SHAPE_RE = re.compile(
    r"^\(?(?:(?P<sec>[0-9]+|[A-Z])\.)?(?P<num>[0-9]+)(?P<let>[a-z]?)\)?$"
)

# A bibliography year typesets exactly like an `\eqno` tag — `Nucl. Phys. B499
# (1997)` ends a wide line with a parenthesized number — and under a flat
# numbering scheme it extends the increasing chain, so the filter below keeps it
# and the scan then predicts one tag fewer than the PDF shows. A four-digit value
# in this range, reached from a sequence still in the low hundreds, is a year:
# no paper numbers equation 71 and then equation 1997.
_YEAR_RANGE = range(1900, 2100)
# The largest equation number a paper may already have printed before a
# four-digit candidate stops looking like a year. Three orders of magnitude below
# it is the gap the heuristic rests on.
_YEAR_SEQUENCE_CEILING = 999

# A line whose right edge sits past this fraction of the page width is at the
# right margin, where `\eqno` puts its tag.
_RIGHT_MARGIN_FRACTION = 0.80
# Column bands merge x-intervals closer than this many points. Every
# single-column layout in the corpus collapses to one band under it.
_BAND_TOLERANCE = 20.0
# How many text lines a merged interval must hold before it counts as a column
# rather than an isolated box out at a margin.
_MIN_BAND_LINES = 4


def tag_key(tag: str) -> tuple[int, int, int, str, str] | None:
    """Sort key for a printed tag, or ``None`` when it is not a tag at all.

    Ordered by numbering *scheme* first — plain `(3)` before `(2.3)` before
    `(A.3)` — because a paper switching schemes at its appendix still numbers
    monotonically within the printed sequence, and comparing `2` against `A`
    numerically would not see that. The literal tag string is the final
    component, so two tags with the same numeric reading (`(1.2)` and `(1.02)`)
    stay distinguishable rather than collapsing into one.

    ``(0)`` and friends are refused: no numbering scheme starts at zero, so a
    zero is always math that happens to be parenthesized.
    """
    match = _TAG_SHAPE_RE.match(tag)
    if not match:
        return None
    number = int(match.group("num"))
    if number == 0:
        return None
    section = match.group("sec")
    if section is None:
        rank, section_value = 0, 0
    elif section.isdigit():
        rank, section_value = 1, int(section)
    else:
        rank, section_value = 2, ord(section)
    return (rank, section_value, number, match.group("let") or "", tag)


def extract_printed_tags(pdf_path: Path) -> list[str] | None:
    """The paper's printed equation numbers in reading order, noise filtered out.

    ``None`` when the PDF is absent or cannot be parsed — an unreadable PDF
    carries exactly as much evidence as a missing one, so the caller treats the
    two identically rather than reading a truncated file as "this paper prints
    no equation numbers".
    """
    if not os.path.isfile(pdf_path):
        return None
    try:
        raw = _page_tags(pdf_path)
    except Exception:  # noqa: BLE001 — any parse failure is an absent PDF
        return None
    return lis_filter(raw)


def _page_tags(pdf_path: Path) -> list[str]:
    """Candidate tags per page, in reading order, before noise filtering."""
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTTextContainer, LTTextLine

    sequence: list[str] = []
    for page_layout in extract_pages(str(pdf_path)):
        right_edge = page_layout.bbox[2]
        lines = [
            text_line
            for element in page_layout
            if isinstance(element, LTTextContainer)
            for text_line in element
            if isinstance(text_line, LTTextLine)
        ]
        bands = _column_bands(lines)
        page_tags: list[tuple[int, float, float, str]] = []
        for text_line in lines:
            text = text_line.get_text().rstrip()
            match = _TAG_TEXT_RE.search(text)
            if not match or not tag_key(match.group(1)):
                continue
            # A tag either *is* the whole box — `\leqno` and any tag typeset in
            # its own box, at whatever x — or ends a line that reaches the right
            # margin, which is where `\eqno` puts it.
            standalone = text.strip() == match.group(0).strip()
            if standalone or text_line.bbox[2] > right_edge * _RIGHT_MARGIN_FRACTION:
                page_tags.append(
                    (
                        _band_of(bands, text_line.bbox),
                        -text_line.bbox[1],
                        text_line.bbox[0],
                        match.group(1),
                    )
                )
        page_tags.sort()
        sequence.extend(tag for _, _, _, tag in page_tags)
    return sequence


def _column_bands(lines: list) -> list[list[float]]:
    """Column x-intervals for one page, merged from *every* text line on it.

    Derived from all lines rather than from the tags alone: a page's columns are
    a property of its body text, and tags are too sparse and too close to one
    margin to reveal them. A single-column page collapses to one band, which
    makes the band component of the sort a no-op there.

    Column separation engages only when the merge leaves more than one interval
    holding at least ``_MIN_BAND_LINES`` lines. A two-column page that clears
    that bar is read column by column, which is its printing order. One that
    does not — its columns too sparse, or bridged into one interval by a
    full-width heading — folds to plain y-ordering, and that fold is wrong only
    where the columns' equations interleave vertically: then the recovered
    sequence disagrees with the source scan's and the gate refuses. Where they
    do not interleave, descending y and column order are the same order and the
    page verifies, on a map whose site-to-number pairing follows from the
    displays' source order being their column order.

    A band the merge leaves holding almost nothing is not a column: on a page
    whose body text is narrower than the type area, a lone `\\eqno` tag box out
    at the right margin merges with nothing and would otherwise become a
    "column" of its own, sorting every tag in it after the whole rest of the
    page. A real column carries body text, so a band under
    ``_MIN_BAND_LINES`` is folded back into the page-wide band rather than
    ordered against it.
    """
    intervals = sorted((line.bbox[0], line.bbox[2]) for line in lines)
    bands: list[list[float]] = []
    counts: list[int] = []
    for x0, x1 in intervals:
        if bands and x0 <= bands[-1][1] + _BAND_TOLERANCE:
            bands[-1][1] = max(bands[-1][1], x1)
            counts[-1] += 1
        else:
            bands.append([x0, x1])
            counts.append(1)
    populated = [band for band, count in zip(bands, counts) if count >= _MIN_BAND_LINES]
    return populated if len(populated) > 1 else []


def _band_of(bands: list[list[float]], box: tuple[float, float, float, float]) -> int:
    centre = (box[0] + box[2]) / 2
    for index, (low, high) in enumerate(bands):
        if low - 1 <= centre <= high + 1:
            return index
    return len(bands)


def lis_filter(sequence: list[str]) -> list[str]:
    """The longest strictly increasing subsequence of ``sequence`` under
    :func:`tag_key`.

    Printed equation numbers increase monotonically through a paper; anything
    parenthesized that does not fit that progression is body text the layout
    rules let through — a citation, a coordinate, a reference back to an earlier
    equation. Taking the longest increasing run keeps the real sequence and
    drops the interlopers, and the result is strictly increasing by
    construction, so it can never contain a duplicate.

    Standard patience-sorting: ``bisect_left`` over the tail keys, so when two
    candidates carry the same key the later occurrence replaces the earlier one
    in its tail slot. A dropped real tag shortens this sequence relative to the
    source scan's prediction, which the gate then refuses — safety does not rest
    on the filter being perfect.

    One candidate is refused outright rather than left to the increasing rule: a
    plain-rank four-digit year, reached from a sequence still in the low
    hundreds, which the increasing rule would otherwise welcome as the paper's
    last equation. Sectioned schemes need no such guard — a plain-rank value
    cannot extend a sectioned chain — and the failure mode is unchanged in kind
    either way, since dropping a real tag can only refuse.
    """
    keys = [tag_key(tag) for tag in sequence]
    tails: list[tuple[int, int, int, str, str]] = []
    tails_index: list[int] = []
    previous: list[int | None] = [None] * len(sequence)
    sequence_max = 0
    for index, key in enumerate(keys):
        if key is None:
            continue
        rank, _, number, _, _ = key
        if (
            rank == 0
            and number in _YEAR_RANGE
            and sequence_max <= _YEAR_SEQUENCE_CEILING
        ):
            continue
        sequence_max = max(sequence_max, number)
        position = bisect_left(tails, key)
        if position == len(tails):
            tails.append(key)
            tails_index.append(index)
        else:
            tails[position] = key
            tails_index[position] = index
        previous[index] = tails_index[position - 1] if position else None
    out: list[str] = []
    cursor: int | None = tails_index[-1] if tails_index else None
    while cursor is not None:
        out.append(sequence[cursor])
        cursor = previous[cursor]
    return out[::-1]
