"""Shared user-project root-guidance helpers common to harness adapters.

Two things live here: the markers that delimit the adapter-managed guidance
block inside a user-project root guidance file, with the merge and read helpers
that work on them and the one writer the adapters call; and the USER RULES
region seeded beside the block. The file is read and written through the
harness-file module, through a link as in place.

A write keeps the file's line endings: the file is read with its line endings
as it has them, a block is written in the line ending most of its lines end in
(a new file's in the host's), and no byte outside the region changes. The file
is replaced through the harness-file module's safe write
(:func:`._harness_files.replace_bytes`), only while it still holds the bytes it
was read as, and is read and edited once more where it changed meanwhile; a
file that already holds what the write would put there is not written. A block
is judged by its text as ``read_text`` reads it, so a block a person's editor
turned to ``\\r\\n`` is still the one it was.

A harness that resolves include lines gets a managed `@` include; a harness that
ingests the root file's raw bytes gets the composed guidance inside the managed
block below. The marker pair is one pair across every adapter that inlines, so a
user reads one convention and the coexistence retire pass recognizes the block
whichever adapter wrote it.

The USER RULES region is a durable, user-owned area seeded once when a
harness adapter first creates a project-root guidance file — ``CLAUDE.md`` for
Claude Code, ``AGENTS.md`` for AGENTS-aware harnesses. It sits OUTSIDE the
adapter's managed block. Regeneration only rewrites the managed block and
preserves everything around it, so user rules placed in this region are
never clobbered by
``openphysics upgrade``.

The marker uses the same HTML-comment delimiter style the managed blocks use
(``<!-- openphysics: ... -->``), so the whole file stays a single consistent
comment-delimited convention.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from . import _harness_files

# The delimiter that opens the user-owned region. A single header marker is
# enough: everything outside the adapter's managed block is preserved on
# regeneration, and this marker gives the user an obvious, named anchor for it.
USER_RULES_MARKER = "<!-- USER RULES -->"

_USER_RULES_GUIDANCE = (
    "<!-- Add project-specific rules for your agents below. OpenPhysics never "
    "edits this section; anything you put here survives `openphysics upgrade`. -->"
)


def user_rules_seed() -> str:
    """The initial USER RULES region seeded into a freshly-created root
    guidance file.

    Returned with a trailing newline so a managed block appended after it is
    cleanly separated. Callers seed this only when creating the file; an
    already-existing file's content (including any user rules) is preserved by
    the managed-block merge and must not be re-seeded.
    """
    return f"{USER_RULES_MARKER}\n{_USER_RULES_GUIDANCE}\n"


# HTML-comment markers delimiting the OpenPhysics-owned region, so user prose
# outside the block survives every recompose verbatim.
MANAGED_GUIDANCE_HEADER = (
    "<!-- openphysics: managed guidance (do not edit this block) -->"
)
MANAGED_GUIDANCE_FOOTER = "<!-- openphysics: end managed guidance -->"


def managed_block_spans(text: str, header: str, footer: str) -> list[tuple[int, int]]:
    """``(start, end)`` for every **well-formed** block, in file order.

    Well-formed means one header, then its own footer, with no second header in
    between. A header whose footer never arrives — a crashed write, a hand edit
    that deleted the closing line, a merge that duplicated half the block — is
    not a block boundary and is skipped: the scan resumes just after it and the
    text it opened stays prose. That is what keeps a later pass from pairing an
    orphaned header with the *next* block's footer and deleting everything
    between them.
    """
    spans: list[tuple[int, int]] = []
    position = 0
    while True:
        start = text.find(header, position)
        if start == -1:
            return spans
        inner = start + len(header)
        end = text.find(footer, inner)
        if end == -1:
            # An orphaned header. Prose, and the scan goes on past it.
            position = inner
            continue
        following = text.find(header, inner)
        if following != -1 and following < end:
            # A nearer header claims that footer; this one is orphaned.
            position = inner
            continue
        spans.append((start, end + len(footer)))
        position = end + len(footer)


def managed_block_bodies(text: str, header: str, footer: str) -> list[str]:
    """The body inside every well-formed block, in file order."""
    return [
        text[start + len(header) : end - len(footer)].strip("\n")
        for start, end in managed_block_spans(text, header, footer)
    ]


_LINE_ENDING = re.compile(r"\r\n|\n|\r")


def as_read(text: str) -> str:
    """``text`` with its line endings as ``read_text`` reads them: ``\\r\\n``
    and a lone ``\\r`` as ``\\n``."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def line_ending(text: str) -> str:
    """The line ending most of the lines of ``text`` end in, counting
    ``\\r\\n``, ``\\n`` and a lone ``\\r`` and nothing else; the first found
    among equals, and ``\\n`` where the text holds none."""
    counts: dict[str, int] = {}
    for match in _LINE_ENDING.finditer(text):
        counts[match.group()] = counts.get(match.group(), 0) + 1
    if not counts:
        return "\n"
    # ``max`` keeps the first of equals, and ``counts`` is in order found.
    return max(counts, key=counts.__getitem__)


def in_host_ending(text: str) -> str:
    """``text``, written with ``\\n``, in the host's line ending: what a new
    file is seeded with."""
    return text if os.linesep == "\n" else text.replace("\n", os.linesep)


def _trailing_line_endings(text: str) -> int:
    """How many line endings ``text`` ends in."""
    count = 0
    end = len(text)
    while end:
        if text.endswith("\r\n", 0, end):
            end -= 2
        elif text[end - 1] in "\r\n":
            end -= 1
        else:
            break
        count += 1
    return count


def appended_block(text: str, block: str) -> str:
    """``text`` with ``block`` (written with ``\\n``, no line ending after it)
    appended in the file's line ending: after the text as it stands, with as
    many line endings added as a blank line before the block still lacks
    (none after a text that ends in a blank line), and a line ending after
    the block. Nothing of ``text`` is stripped."""
    ending = line_ending(text)
    written = block.replace("\n", ending)
    if not text:
        return written + ending
    lacking = max(0, 2 - _trailing_line_endings(text))
    return text + ending * lacking + written + ending


def without_spans(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """``text`` with each ``(start, end)`` span cut out, and with it the one
    line ending (``\\r\\n``, ``\\n`` or ``\\r``) that terminates it; every
    other byte stays where it was."""
    kept: list[str] = []
    last = 0
    for start, end in sorted(spans):
        kept.append(text[last:start])
        match = _LINE_ENDING.match(text, end)
        last = match.end() if match is not None else end
    kept.append(text[last:])
    return "".join(kept)


def render_managed_guidance(
    existing: str, block_body: str, *, previous_body: str | None = None
) -> str:
    """Install ``block_body`` as the OpenPhysics managed block, in place.

    The block is identified by its **content**, never by its position. Which
    well-formed block the new body goes into, in order:

    1. one already carrying this body — the file is current, and comes back
       byte-identical;
    2. one carrying ``previous_body``, the body the last compose staged — that
       is the block this adapter installed, wherever in the file it sits;
    3. otherwise the first well-formed block;
    4. otherwise a fresh block appended to the file
       (:func:`appended_block`).

    A block is compared with the body, and with ``previous_body``, as
    ``read_text`` reads both, so a block whose line endings an editor changed
    still carries the body it carried. The block is written in the line ending
    most of the file's lines end in (:func:`line_ending`).

    Rule 2 is what keeps a user's own copy of the markers safe. Someone who
    quotes the block as documentation above the real one has a well-formed pair
    ahead of it; without the previous body to recognize the real block by, a
    changed composition would land in the quotation and overwrite the words they
    wrote. With no staging copy to read — a fresh clone, a first compose — rule 3
    applies, which is the same first-block choice as before.

    Nothing outside the one replaced span is touched: no other occurrence of the
    markers is moved, merged or removed, and no byte outside the block changes.
    Retiring, not composing, is what removes a block that should no longer be
    there.
    """
    block = (
        f"{MANAGED_GUIDANCE_HEADER}\n{as_read(block_body).rstrip()}\n"
        f"{MANAGED_GUIDANCE_FOOTER}"
    )
    spans = managed_block_spans(
        existing, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
    )
    if not spans:
        return appended_block(existing, block)
    for start, end in spans:
        if as_read(existing[start:end]) == block:
            return existing
    target = spans[0]
    if previous_body is not None:
        wanted = as_read(previous_body).strip()
        for start, end in spans:
            body = existing[start + len(MANAGED_GUIDANCE_HEADER) : end - len(MANAGED_GUIDANCE_FOOTER)]
            if as_read(body).strip("\n").strip() == wanted:
                target = (start, end)
                break
    start, end = target
    return existing[:start] + block.replace("\n", line_ending(existing)) + existing[end:]


ROOT_GUIDANCE_NOT_WRITABLE = (
    "OpenPhysics root guidance is not installed in {path}, and the file cannot "
    "be written ({reason})."
)
ROOT_GUIDANCE_DIFFERS_NOT_WRITABLE = (
    "The OpenPhysics guidance block in {path} differs from the generated bundle, "
    "and the file cannot be written ({reason})."
)
ROOT_GUIDANCE_INSTALL_BY_HAND = (
    "Make {path} a file OpenPhysics can write and recompose, or install the "
    "block by hand from {staging}, between the OpenPhysics guidance markers."
)


def guidance_write_refusal(
    path: Path, read: _harness_files.Cannot | None = None
) -> _harness_files.Cannot | None:
    """What a write of the root guidance file at ``path`` would meet, nothing
    written: ``read``, the answer of the read the row made, where it is a
    :class:`._harness_files.Cannot` other than absent; else the dry run of the
    replacement (:func:`._harness_files.replace_refusal`). ``None`` where the
    write would be made."""
    if read is not None and read.kind != _harness_files.ABSENT:
        return read
    return _harness_files.replace_refusal(path)


def rewrite_exact(
    path: Path, edit: Callable[[str | None], str | None]
) -> _harness_files.Cannot | None:
    """Read the file at ``path`` with its line endings as it has them
    (``None`` for one that is absent), ask ``edit`` for its new text
    (``None``, or the text it was given: nothing to write), and put that text
    in the file's place while the file still holds what was read
    (:func:`._harness_files.replace_bytes`); where it changed meanwhile, once
    more from a fresh read.

    Answers ``None`` once the text is there or nothing was to be written, and
    otherwise the read's :class:`._harness_files.Cannot` (one other than
    absent, ``edit`` then not asked), the write's, or ``not_utf8`` for a new
    text that does not encode.
    """
    cannot: _harness_files.Cannot | None = None
    for _attempt in range(2):
        current = _harness_files.read_text_exact(path)
        if isinstance(current, _harness_files.Cannot):
            if current.kind != _harness_files.ABSENT:
                return current
            current = None
        new = edit(current)
        if new is None or new == current:
            return None
        try:
            data = new.encode("utf-8")
        except UnicodeEncodeError as exc:
            return _harness_files.Cannot(_harness_files.NOT_UTF8, Path(path), exc)
        cannot = _harness_files.replace_bytes(
            path, data, expected=None if current is None else current.encode("utf-8")
        )
        if cannot is None or cannot.kind != _harness_files.CHANGED:
            return cannot
    return cannot


def write_managed_guidance(
    path: Path, body: str, *, previous_body: str | None = None
) -> str | _harness_files.Cannot:
    """Install ``body`` as the managed guidance block in the root guidance
    file at ``path``, through a link as in place; answer the file's text as
    ``read_text`` reads it once the block is there, or why it is not.

    A file that is absent or holds only white space is written as a new one,
    seeded with the USER RULES region in the host's line ending. The block goes
    in as :func:`render_managed_guidance` places it; a file the merge leaves
    as it was is not written, whatever its mode. A file that cannot be read as
    UTF-8 or written is left as it stands, and the answer is why
    (:func:`rewrite_exact`).
    """
    merged: list[str] = []

    def edit(current: str | None) -> str:
        existing = current if current is not None and current.strip() else None
        if existing is None:
            # Fresh file: seed the durable USER RULES region outside the
            # managed block so the user has an obvious, upgrade-safe place for
            # their own rules. Only on creation — an existing file's prose is
            # preserved by the managed-block merge.
            existing = in_host_ending(user_rules_seed())
        merged[:] = [render_managed_guidance(existing, body, previous_body=previous_body)]
        return merged[0]

    cannot = rewrite_exact(Path(path), edit)
    if cannot is not None:
        return cannot
    return as_read(merged[0])


def read_previous_staged_body(staging_path: Path) -> str | None:
    """The block body the last compose staged, read before this one overwrites
    it; ``None`` when there is no staging copy to read, or the copy cannot be
    read as UTF-8 text (one that is not a regular file or is larger than
    16 MiB among them).

    It is how :func:`render_managed_guidance` recognizes the block this adapter
    installed among any others carrying the same markers, so the caller must
    read it *before* writing the new staging copy.
    """
    body = _harness_files.read_text(staging_path)
    return None if isinstance(body, _harness_files.Cannot) else body


def extract_managed_guidance(text: str) -> str | None:
    """The body inside the first well-formed OpenPhysics managed block, or
    ``None`` when the file carries none."""
    bodies = managed_block_bodies(
        text, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
    )
    return bodies[0] if bodies else None
