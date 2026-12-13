r"""Static equation-number scanning, and the PDF verification gate over it.

The scanner reads a paper's TeX source and predicts the printed equation-number
sequence without compiling anything: no engine, no macro packages, no
subprocess. It carries every numbering vocabulary the corpus showed — TeX's own
`\eqno`/`\leqno` primitives, plain.tex's `\eqalignno` row tags, harvmac's
`\eqn`/`\eqnn`/`\eqna` under `\newsec`/`\appendix`, phyzzx's trailing `\eqn`
under `\chapter`, and the standard LaTeX display environments — merged in source
order, following the `\input` chain.

A static prediction is a claim, so nothing it produces is trusted on its own.
:func:`verify_and_build` checks the predicted sequence against the printed
sequence extracted independently from the paper's own PDF (:mod:`pdf_tags`) and
refuses on any disagreement. The two derivations share no code and no inputs
beyond the paper itself, so agreement of the full sequences is what makes the
site↔number pairing sound — and a refusal, never a wrong map, is the failure
mode.

Hostile-source posture: files are read only from inside the paper's own source
tree (`\input` targets resolving outside it are skipped, as macro packages),
cycles are guarded, and nothing here spawns a process.
"""

from __future__ import annotations

import os
import re
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path

from ..latex.tex_format import strip_comments


# Bumped when the grammar below changes in a way that could alter a prediction.
# Recorded in the cache metadata; a bump invalidates every map built under an
# older scanner.
SCANNER_VERSION = 2

# How far after an `\eqna` allocation the display carrying its lettered
# placements may start. Placements live inside the `$$…$$` that follows the
# allocation; an unbounded search would bind an unrelated later display.
_EQNA_DISPLAY_WINDOW = 500

# The refusal causes recorded in ``eq_index_status`` as ``index_unverified:<cause>``.
CAUSE_PDF_MISSING = "pdf_missing"
CAUSE_SEQUENCE_MISMATCH = "sequence_mismatch"
CAUSE_DUPLICATE_TAGS = "duplicate_tags"

# The row statuses a refusal settles. ``plain_tex_index_unsupported`` is the
# distinct case where the scan recognized nothing at all while the PDF plainly
# prints equation numbers — an idiom outside the grammar, not a disagreement.
STATUS_UNVERIFIED_PREFIX = "index_unverified:"
STATUS_UNSUPPORTED = "plain_tex_index_unsupported"


@dataclass(frozen=True)
class EqSite:
    """One predicted numbering site: the tag it prints, and where it is written."""

    number: str
    file: str
    line: int
    label: str | None = None


class ScanRefused(Exception):
    """The scan produced no usable prediction for this paper.

    Raised for the source-side refusals — an unrecognized numbering scheme the
    scanner will not guess at. Distinct from a *gate* refusal, which is about
    the prediction disagreeing with the PDF.
    """


# --- plain-TeX / harvmac / phyzzx vocabulary ---------------------------------

# One alternation over the whole file so sites of every kind arrive in source
# order, which is what makes the emitted sequence monotone.
#
# harvmac's `\appendix` is matched on its full two-argument shape — a single
# capital letter naming the appendix, then its title — because LaTeX spells its
# own appendix switch `\appendix` with no argument at all. Matching a lone
# `\appendix` followed by whatever brace group happens to come next would read a
# LaTeX document's heading text as an equation-number prefix.
_PLAIN_TOKEN_RE = re.compile(
    r"""
      \\newsec\b
    | \\chapter\b
    | \\appendix\s*\{(?P<app>[A-Z])\}\s*(?=\{)
    | \\eqn\\(?P<eqn>[A-Za-z@]+)\s*\{
    | \\eqn\\(?P<eqnp>[A-Za-z@]+)
    | \\eqnn\\(?P<eqnn>[A-Za-z@]+)
    | \\eqna\\(?P<eqna>[A-Za-z@]+)
    | \\l?eqno\s*\((?P<lit>[0-9A-Za-z.\\ ']{1,12})\)
    | &\s*\((?P<row>[0-9][0-9a-z.]{0,8}|[A-Z]\.[0-9a-z.]{0,8})\)\s*(?=\\cr|\}|\s*$)
    | \\input\s*\{(?P<inpb>[^}]+)\}
    | \\input\s+(?P<inp>[A-Za-z0-9_./-]+)
    """,
    re.VERBOSE | re.MULTILINE,
)

_LITERAL_TAG_RE = re.compile(r"[0-9A-Z][0-9a-z.]*\Z")


# --- LaTeX vocabulary ---------------------------------------------------------

_NUMBERED_ROW_ENVS = ("eqnarray", "align", "gather", "flalign", "alignat")
_NUMBERED_SINGLE_ENVS = ("equation", "multline")
_ALL_ENVS = _NUMBERED_ROW_ENVS + _NUMBERED_SINGLE_ENVS

# `alignat` takes a mandatory column-count argument. It is part of the opening
# delimiter, not of the first row: leaving it in the body would start row 1's
# span at `{2}` rather than at its own mathematics, and the reported line would
# fall back to the `\begin` line.
_ENV_BEGIN_RE = re.compile(
    r"\\begin\s*\{(?P<env>" + "|".join(_ALL_ENVS) + r")(?P<star>\*?)\}"
    r"(?:\s*\{[0-9]+\})?"
)
_SECTION_RE = re.compile(r"\\section\b")
_APPENDIX_RE = re.compile(r"\\appendix\b(?!\s*\{[A-Z]\}\s*\{)")
_NUMBERWITHIN_RE = re.compile(r"\\numberwithin\s*\{equation\}\s*\{section\}")
# The one `\theequation` redefinition shape the scanner recognizes: a section
# prefix, a dot, then the equation counter. Anything else (subsection-level
# schemes, custom formats) is a scheme it cannot reproduce.
_THEEQUATION_SECTION_RE = re.compile(
    r"\\(?:re)?newcommand\s*\{?\\theequation\}?\s*\{\\the(?:section)\.?\\arabic\{equation\}\}"
    r"|\\def\s*\\theequation\s*\{\\the(?:section)\.?\\arabic\{equation\}\}"
    r"|\\renewcommand\s*\{?\\theequation\}?\s*\{\\thesection\.\\arabic\{equation\}\}"
)
_THEEQUATION_ANY_RE = re.compile(r"\\(?:re)?newcommand\s*\{?\\theequation\}?|\\def\s*\\theequation")
_SUBEQUATIONS_RE = re.compile(r"\\begin\s*\{subequations\}")
_BEGIN_DOCUMENT_RE = re.compile(r"\\begin\s*\{document\}")
# A macro *definition* whose body opens a display environment. The `\begin`
# inside it is the macro's text, not an equation the document prints — a paper
# defining `\newcommand{\be}{\begin{equation}}` prints nothing at that line.
_MACRO_DEFINITION_RE = re.compile(
    r"\\(?:re)?newcommand\s*\*?\s*\{?\s*\\[A-Za-z@]+\s*\}?(?:\s*\[[^\]]*\])*\s*\{"
    r"|\\(?:re)?newenvironment\s*\*?\s*\{[^}]*\}(?:\s*\[[^\]]*\])*\s*\{"
    r"|\\def\s*\\[A-Za-z@]+\s*(?:#[0-9])*\s*\{"
)

_LABEL_OPEN_RE = re.compile(r"\\label\s*\{")
_TAG_OPEN_RE = re.compile(r"\\tag\s*\*?\s*\{")
_NONUMBER_RE = re.compile(r"\\nonumber\b|\\notag\b")
_ROW_SEP_RE = re.compile(r"\\\\")

# A definition whose name is captured, so a body that turns out to be nothing but
# an environment delimiter can be registered under it. Parameterized definitions
# are excluded by construction: an alias for `\begin{equation}` takes no
# argument, and a macro that does take one is doing something else.
_ALIAS_DEFINITION_RE = re.compile(
    r"\\(?:re)?newcommand\s*\*?\s*\{?\s*\\(?P<nc>[A-Za-z@]+)\s*\}?\s*\{"
    r"|\\def\s*\\(?P<df>[A-Za-z@]+)\s*\{"
)
# The whole of an alias body: one environment delimiter and nothing else. The
# anchors are what keep this bounded — a body carrying so much as a `\nonumber`
# beside its `\begin` is not a delimiter alias and registers nothing.
_ALIAS_BODY_RE = re.compile(
    r"\A\s*\\(?P<kind>begin|end)\s*\{(?P<env>[A-Za-z]+)(?P<star>\*?)\}"
    r"(?:\s*\{[0-9]+\})?\s*\Z"
)


def _braced_argument(text: str, pattern: re.Pattern[str], start: int = 0) -> str | None:
    """The brace-matched argument of the first ``pattern`` match, or ``None``.

    Labels and tags routinely nest braces — `\\label{eq:a_{ij}}` is ordinary
    subscript notation — so the argument is read by matching braces rather than
    by scanning to the first `}`, which would truncate the key a `label` query
    arrives with.
    """
    match = pattern.search(text, start)
    if match is None:
        return None
    end = _match_brace(text, match.end() - 1)
    if end < 0:
        return None
    return text[match.end() : end - 1]


_ENV_END_RE = re.compile(r"\\end\s*\{(?P<env>[A-Za-z]+)(?P<star>\*?)\}")


def _env_end_index(
    text: str,
    alias_table: dict[str, _EnvAlias],
    alias_uses: list[re.Match[str]],
) -> dict[tuple[str, str], list[int]]:
    r"""Every closing delimiter in ``text``, grouped by the environment it closes.

    One pass per file instead of one per environment: the offsets under each
    `(env, star)` key arrive in source order, so :func:`_find_env_end` finds a
    body's end by bisecting rather than re-scanning the rest of the file. A
    paper writing a thousand displays otherwise re-reads its own tail a thousand
    times.

    Literal `\end{env}` and closer aliases go into the same list, since either
    one ends the body — whichever comes first.
    """
    index: dict[tuple[str, str], list[int]] = {}
    for match in _ENV_END_RE.finditer(text):
        index.setdefault((match.group("env"), match.group("star")), []).append(match.start())
    for match in alias_uses:
        alias = alias_table[match.group("name")]
        if not alias.opens:
            index.setdefault((alias.env, alias.star), []).append(match.start())
    for offsets in index.values():
        offsets.sort()
    return index


def _find_env_end(
    end_index: dict[tuple[str, str], list[int]],
    env: str,
    star: str,
    start: int,
) -> int:
    """Index of the environment's body-end, or ``-1`` when unterminated.

    The body ends at whichever comes first: the literal `\\end{env}`, or a
    closer alias standing for it. A source that opens its displays with `\\be`
    normally closes them with `\\ee`, and reading past that to some later
    literal `\\end` would swallow every display in between into one body.

    One level, no nesting: the first closing delimiter at or after ``start``
    ends the body. Same-environment nesting cannot occur in a compilable
    document — LaTeX's `equation`, `align` and their kin are all display-math
    environments, and TeX cannot open display math while already in it — so the
    first `\\end{equation}` after a `\\begin{equation}` is always its own.
    """
    offsets = end_index.get((env, star))
    if not offsets:
        return -1
    position = bisect_left(offsets, start)
    return offsets[position] if position < len(offsets) else -1


def _alias_occurrences(
    text: str, alias_table: dict[str, _EnvAlias], start: int = 0
) -> list[re.Match[str]]:
    r"""Every use of a defined alias in ``text``, in source order.

    Control-sequence names are matched longest-first and cut off at a letter, so
    `\beq` is never read as a use of `\be`.
    """
    if not alias_table:
        return []
    names = "|".join(re.escape(name) for name in sorted(alias_table, key=len, reverse=True))
    pattern = re.compile(r"\\(?P<name>" + names + r")(?![A-Za-z@])")
    return list(pattern.finditer(text, start))


def _macro_definition_spans(text: str) -> list[tuple[int, int]]:
    """The `(start, end)` offsets of every macro-definition body in ``text``.

    A `\\begin{equation}` written inside `\\newcommand{\\be}{…}` is the macro's
    replacement text, not a display the document typesets; counting it inserts a
    phantom equation ahead of every real one and shifts the whole predicted
    sequence. Uses of the macro are invisible to a static scan either way, so
    such a paper still refuses at the gate — but it refuses for the honest
    reason rather than on a miscount.

    Brace-matched from the body's opening `{`; an unbalanced definition (a
    truncated file) yields no span rather than swallowing the rest of the file.
    """
    spans: list[tuple[int, int]] = []
    for match in _MACRO_DEFINITION_RE.finditer(text):
        if spans and match.start() < spans[-1][1]:
            continue  # a nested definition, already inside a skipped body
        if _THEEQUATION_ANY_RE.match(text, match.start()):
            # Redefining `\theequation` *is* the document's numbering scheme,
            # not an ordinary macro: it must stay visible to the scheme rules.
            continue
        end = _match_brace(text, match.end() - 1)
        if end > 0 and _THEEQUATION_ANY_RE.search(text, match.end(), end):
            # A wrapper whose body redefines `\theequation` — an
            # `\appendix`-style macro, typically. The redefinition takes effect
            # wherever the wrapper is *invoked*, which a static scan cannot see,
            # so the body stays visible and the scheme rules refuse the paper
            # rather than the scan silently keeping the outgoing scheme.
            continue
        if end > 0:
            spans.append((match.start(), end))
    return spans


@dataclass(frozen=True)
class _EnvAlias:
    """A user macro that stands for one environment delimiter."""

    opens: bool
    env: str
    star: str


def _alias_table(text: str) -> dict[str, _EnvAlias]:
    r"""The environment-delimiter aliases this source defines for itself.

    `\def\be{\begin{equation}}` and `\def\ee{\end{equation}}` is the single most
    common way the corpus writes displays, and to a scanner reading only literal
    `\begin`/`\end` such a paper has no equations at all. Registering the pair
    lets the displays be counted; nothing else about the macro vocabulary is
    interpreted.

    Only a body that is *exactly* one delimiter registers, matched over the
    brace-matched body with both ends anchored. One level: an alias whose body
    names another alias rather than a literal `\begin` registers nothing, so no
    chain is ever followed. Environment names are not filtered here — an alias
    for `\begin{array}` registers as one, and simply never matches a numbered
    environment when the scan consults the table.

    A wrong inference can only mispredict, and a misprediction is a gate
    refusal: the alias table can cost a paper its index, never corrupt one.
    """
    table: dict[str, _EnvAlias] = {}
    for match in _ALIAS_DEFINITION_RE.finditer(text):
        name = match.group("nc") or match.group("df")
        end = _match_brace(text, match.end() - 1)
        if end < 0:
            continue
        body = _ALIAS_BODY_RE.match(text[match.end() : end - 1])
        if body is None:
            continue
        table[name] = _EnvAlias(
            opens=body.group("kind") == "begin",
            env=body.group("env"),
            star=body.group("star"),
        )
    return table


def _match_brace(text: str, open_index: int) -> int:
    """Index just past the `}` matching the `{` at ``open_index``, or ``-1``.

    TeX's own escaping rule: a brace preceded by an odd number of backslashes is
    a literal character, not a grouping token.
    """
    depth = 0
    index = open_index
    while index < len(text):
        char = text[index]
        if char in "{}":
            backslashes = 0
            probe = index - 1
            while probe >= 0 and text[probe] == "\\":
                backslashes += 1
                probe -= 1
            if backslashes % 2 == 0:
                depth += 1 if char == "{" else -1
                if depth == 0:
                    return index + 1
        index += 1
    return -1


def _split_rows(body: str) -> list[tuple[int, str]]:
    """Row spans of a `\\\\`-delimited environment body: ``(offset, text)``.

    A row's span runs from just after the `\\\\` that opened it to just before
    the `\\\\` that closes it, which is exactly the span LaTeX's counter timing
    binds a `\\label` to — a `\\label` written between two rows sits in the
    following row's span and takes the following row's number.

    The span is a *binding* span, not a line span: it opens at the end of the
    previous source line, where the `\\\\` sits. :func:`_row_line` derives the
    reported line from the row's own content instead.
    """
    rows: list[tuple[int, str]] = []
    cursor = 0
    for separator in _ROW_SEP_RE.finditer(body):
        rows.append((cursor, body[cursor : separator.start()]))
        cursor = separator.end()
    rows.append((cursor, body[cursor:]))
    return rows


_ROW_LEAD_WS_RE = re.compile(r"\s*")
_ROW_LEAD_FLAG_RE = re.compile(r"\\(?:nonumber|notag)\b")


def _row_content_offset(row_text: str) -> int:
    """Where a row's mathematics starts, past any leading number markup.

    Skips whitespace and whole `\\label{…}` / `\\tag{…}` / `\\nonumber` tokens,
    brace-matching the arguments so a nested-brace label does not leave its own
    tail behind as apparent content.
    """
    index = 0
    while index < len(row_text):
        whitespace = _ROW_LEAD_WS_RE.match(row_text, index)
        index = whitespace.end() if whitespace else index
        flag = _ROW_LEAD_FLAG_RE.match(row_text, index)
        if flag is not None:
            index = flag.end()
            continue
        for pattern in (_LABEL_OPEN_RE, _TAG_OPEN_RE):
            opener = pattern.match(row_text, index)
            if opener is not None:
                end = _match_brace(row_text, opener.end() - 1)
                if end > 0:
                    index = end
                    break
        else:
            return index
    return index


def _line_offsets(text: str) -> list[int]:
    """The offset of every newline in ``text``, in order.

    Counting newlines from the start of the file for each site is quadratic in
    a paper's own length; bisecting this once-built list is not.
    """
    return [match.start() for match in re.finditer("\n", text)]


def _line_at(line_offsets: list[int], offset: int) -> int:
    """The 1-based source line ``offset`` falls on."""
    return bisect_left(line_offsets, offset) + 1


def _row_line(line_offsets: list[int], row_start: int, row_text: str) -> int:
    """The source line a row's equation is written on.

    A row's binding span opens immediately after the `\\\\` that ended the
    previous row, and that `\\\\` is the last thing on the previous source line
    — so the span's own start sits one line early, and the first row's span
    starts on the `\\begin{env}` line. The line is therefore taken from the
    row's own content.

    Markup the row carries *about* its number — a `\\label` written on its own
    line between two rows, a `\\tag`, a `\\nonumber` — is skipped along with the
    whitespace: the coordinate a `file_line` query arrives with is where the
    mathematics is typed, not where its label happens to sit. A row that is
    nothing but such markup falls back to its span start.
    """
    content = _row_content_offset(row_text)
    if content >= len(row_text):
        content = len(row_text) - len(row_text.lstrip())
        if content >= len(row_text):
            content = 0
    return _line_at(line_offsets, row_start + content)


class _Counter:
    """The equation counter and its printed prefix.

    Plain TeX's harvmac/phyzzx counters and LaTeX's `equation` counter are the
    same shape — a prefix that a sectioning command resets and a number that
    each site advances — so one object serves both vocabularies and their sites
    interleave in one monotone sequence.
    """

    def __init__(self) -> None:
        self.secno = 0
        self.secsym = ""
        self.meqno = 1
        # LaTeX only: whether a section prefix is in force at all, and whether
        # the appendix has started (sections letter rather than number).
        self.latex_sectioned = False
        self.latex_appendix = False
        # The LaTeX section count, kept apart from ``secno`` because `\section`
        # is also an ordinary macro name a plain-TeX paper may define for its
        # own headings. Counting those into the harvmac/phyzzx counter would
        # corrupt a paper that numbers by its own literal tags.
        self.latex_secno = 0

    def next_number(self) -> str:
        number = f"{self.secsym}{self.meqno}"
        self.meqno += 1
        return number

    def new_section(self) -> None:
        self.secno += 1
        self.secsym = f"{self.secno}."
        self.meqno = 1

    def new_named_section(self, name: str) -> None:
        self.secsym = f"{name.strip()}."
        self.meqno = 1

    def new_latex_section(self) -> None:
        """A `\\section`. Its own counter advances whether or not equation
        numbers currently carry a prefix — a scheme switched on mid-document
        starts printing the section the document is already in, so the count
        has to have been kept — but it never touches the equation counter
        unless a section-prefixed scheme is actually in force."""
        self.latex_secno += 1
        if not self.latex_sectioned:
            return
        self.secsym = self._latex_prefix()
        self.meqno = 1

    def adopt_latex_section_prefix(self) -> None:
        """Switch on section-prefixed numbering where the document stands.

        `\\numberwithin` written mid-document prefixes from that point with the
        section already in force and leaves the equation counter alone — verified
        by compiling: `(1)`, then `(1.2)` in the same section, then `(2.1)`.
        """
        self.latex_sectioned = True
        self.secsym = self._latex_prefix()

    def _latex_prefix(self) -> str:
        """The prefix a section-numbered equation carries where the counter stands.

        The prefix is whatever the section counter renders as, including before
        any `\\section` has run. Compile-verified in both directions:
        `\\numberwithin{equation}{section}` in the preamble with displays ahead
        of the first section prints `(0.1)`, `(0.2)`, then `(1.1)`; after
        `\\appendix` resets the section counter to zero, `\\Alph{0}` renders as
        nothing at all and the same displays print `(.3)`, `(.4)` — the equation
        counter carrying on, since only a `\\section` resets it.
        """
        if self.latex_appendix:
            if self.latex_secno < 1:
                return "."
            return f"{chr(ord('A') + self.latex_secno - 1)}."
        return f"{self.latex_secno}."

    def start_latex_appendix(self) -> None:
        """`\\appendix`: sections letter from here, and the section counter resets.

        The prefix is refreshed on the spot because the reset is visible to any
        display written before the first appendix `\\section` — compile-verified,
        such a display prints `(.3)`, the empty rendering of `\\Alph{0}` over an
        equation counter that only a `\\section` would have reset.
        """
        self.latex_appendix = True
        self.latex_secno = 0
        if self.latex_sectioned:
            self.secsym = self._latex_prefix()


def _resolve_input(
    source_root: Path, current: Path, target: str
) -> tuple[Path, str] | None:
    """An `\\input` target as ``(path, tree-relative name)``, or ``None``.

    Bare-name inputs resolve against the inputting file's directory and against
    the tree root, matching how the compile's ``TEXINPUTS`` is built. A target
    resolving outside the tree is a macro package (`\\input harvmac`), not part
    of the paper: skipped, never read. This is where confinement is enforced —
    both the literal path and the symlink it may point through are checked.
    """
    root = Path(os.path.realpath(source_root))
    for base in (current.parent, source_root):
        for name in (target, f"{target}.tex"):
            candidate = base / name
            try:
                resolved = Path(os.path.realpath(candidate))
            except OSError:
                continue
            # The unresolved path must sit inside the tree (no `..` escape) and
            # so must what it resolves to (no symlink out).
            try:
                relative = candidate.absolute().relative_to(source_root.absolute())
            except ValueError:
                continue
            if not resolved.is_relative_to(root):
                continue
            if os.path.isfile(resolved):
                return candidate, relative.as_posix()
    return None


def scan_equation_sites(source_dir: Path, main_tex: str) -> list[EqSite]:
    """Predict this paper's printed equation-number sequence from its source.

    Returns the sites in printing order with the original-source `(file, line)`
    each is written at, and the `\\label`/`\\eqn` name where the source carries
    one. An empty list means "no numbering site recognized", which is not itself
    an error — the gate decides whether that is a paper with no numbered
    equations or a scheme the scanner does not read.

    Raises :class:`ScanRefused` when the source declares a numbering scheme the
    scanner cannot reproduce (an unrecognized `\\theequation` redefinition, or
    `subequations`); the caller falls through to the format's compile probe.
    """
    sites: list[EqSite] = []
    counter = _Counter()
    seen: set[Path] = set()
    # Accumulated across the `\input` chain: papers routinely keep their macro
    # definitions in one file and their displays in another.
    aliases: dict[str, _EnvAlias] = {}

    def walk(path: Path, relative: str) -> None:
        """Scan one file, reporting its sites under ``relative``.

        ``relative`` is the file's path *within the source tree*, carried down
        rather than derived from the resolved path: a tree containing symlinks
        resolves outside itself, and the name the records must carry is the one
        the paper's own `\\input` chain names — the name a `file_line` query
        arrives with. Confinement is enforced where the target is resolved, not
        here.
        """
        resolved = Path(os.path.realpath(path))
        if resolved in seen:
            return
        seen.add(resolved)
        try:
            raw = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        _scan_text(strip_comments(raw), relative, path)

    def _scan_text(text: str, relative: str, path: Path) -> None:
        # A macro definition's body is replacement text, not document content:
        # nothing inside it is scanned, so neither a `\begin{equation}` written
        # there nor a `\theequation` appearing there is read as the document's.
        definitions = _macro_definition_spans(text)
        # Read before the definitions are skipped over, since an alias is
        # discovered precisely by reading a definition's body.
        aliases.update(_alias_table(text))

        def in_definition(offset: int) -> bool:
            return any(start <= offset < end for start, end in definitions)

        # Every use of an alias in this file, read once and reused: the
        # subequations check, the closing-delimiter index and the event list all
        # ask the same question of the same offsets.
        alias_uses = _alias_occurrences(text, aliases)

        # `subequations` renumbers its contents `1a`, `1b`, … — a scheme the
        # scanner does not reproduce, so a paper using it gets no prediction.
        # An alias standing for the delimiter is the same environment: reading
        # only the literal spelling would let `\def\bsub{\begin{subequations}}`
        # slip past and predict a plain `1`, `2` where the paper prints `1a`,
        # `1b`.
        if any(
            not in_definition(match.start()) for match in _SUBEQUATIONS_RE.finditer(text)
        ) or any(
            not in_definition(match.start())
            and aliases[match.group("name")].opens
            and aliases[match.group("name")].env == "subequations"
            for match in alias_uses
        ):
            raise ScanRefused("subequations")

        scheme_offsets = [
            match.start()
            for pattern in (_NUMBERWITHIN_RE, _THEEQUATION_SECTION_RE)
            for match in pattern.finditer(text)
            if not in_definition(match.start())
        ]
        unrecognized = [
            match.start()
            for match in _THEEQUATION_ANY_RE.finditer(text)
            if not in_definition(match.start())
            and not any(
                other.start() <= match.start() < other.end()
                for other in _THEEQUATION_SECTION_RE.finditer(text)
            )
        ]
        if unrecognized:
            raise ScanRefused("theequation_redefined")

        # A directive written in the preamble governs the whole document, so it
        # is in force before the first equation is reached; one written after
        # `\begin{document}` takes effect where it stands, and the equations
        # ahead of it keep the numbering they were printed with. Verified by
        # compiling: a mid-document `\numberwithin` prints `(1)` then `(2.1)`.
        body_start = _BEGIN_DOCUMENT_RE.search(text)
        preamble_end = body_start.start() if body_start else 0
        deferred_scheme = sorted(
            offset for offset in scheme_offsets if offset >= preamble_end
        )
        if any(offset < preamble_end for offset in scheme_offsets):
            # Adopted rather than just flagged: the prefix is in force from the
            # first display, including one written before any `\section`, where
            # the still-zero section counter prints as `(0.n)`.
            counter.adopt_latex_section_prefix()
            deferred_scheme = []

        # Every closing delimiter in the file, indexed once. Each environment
        # then finds its own end by bisection.
        end_index = _env_end_index(text, aliases, alias_uses)
        line_offsets = _line_offsets(text)

        # Both vocabularies scanned in one pass over the same offsets, so the
        # emitted order is source order regardless of which idiom a site uses.
        events: list[tuple[int, str, object]] = []
        for match in _PLAIN_TOKEN_RE.finditer(text):
            events.append((match.start(), "plain", match))
        for match in _ENV_BEGIN_RE.finditer(text):
            events.append((match.start(), "env", match))
        for match in alias_uses:
            events.append((match.start(), "alias", match))
        for match in _SECTION_RE.finditer(text):
            events.append((match.start(), "section", match))
        for match in _APPENDIX_RE.finditer(text):
            events.append((match.start(), "appendix", match))
        for offset in deferred_scheme:
            events.append((offset, "scheme", None))
        events.sort(key=lambda item: item[0])

        skip_until = 0
        for offset, kind, payload in events:
            if offset < skip_until or in_definition(offset):
                continue
            if kind == "scheme":
                counter.adopt_latex_section_prefix()
                continue
            match = payload  # type: ignore[assignment]
            line = _line_at(line_offsets, offset)
            if kind == "section":
                counter.new_latex_section()
            elif kind == "appendix":
                counter.start_latex_appendix()
            elif kind == "env":
                skip_until = _emit_environment(
                    text, match, relative, line, sites, counter, end_index, line_offsets
                )
            elif kind == "alias":
                # Only an opener starts an environment. A closer reached here is
                # one whose opener was never scanned (a stray `\ee`), and it
                # opens nothing.
                alias = aliases[match.group("name")]
                if alias.opens and alias.env in _ALL_ENVS:
                    skip_until = _emit_environment(
                        text,
                        match,
                        relative,
                        line,
                        sites,
                        counter,
                        end_index,
                        line_offsets,
                        alias=alias,
                    )
            else:
                _emit_plain(text, match, relative, line, sites, counter, path)

    def _emit_plain(
        text: str,
        match: re.Match[str],
        relative: str,
        line: int,
        out: list[EqSite],
        state: _Counter,
        path: Path,
    ) -> None:
        head = match.group(0)
        if head.startswith((r"\newsec", r"\chapter")):
            state.new_section()
            return
        if match.group("app") is not None:
            state.new_named_section(match.group("app"))
            return
        target = match.group("inpb") or match.group("inp")
        if target is not None:
            child = _resolve_input(source_dir, path, target.strip())
            if child is not None:
                walk(*child)
            return
        name = match.group("eqn") or match.group("eqnp") or match.group("eqnn")
        if name is not None:
            out.append(EqSite(state.next_number(), relative, line, name))
            return
        eqna = match.group("eqna")
        if eqna is not None:
            base = state.next_number()
            for letter in _eqna_letters(text, match.end(), eqna):
                out.append(EqSite(f"{base}{letter}", relative, line, eqna))
            return
        literal = match.group("lit")
        if literal is not None:
            tag = literal.replace(" ", "")
            if _LITERAL_TAG_RE.match(tag):
                out.append(EqSite(tag, relative, line, None))
            return
        row = match.group("row")
        if row is not None:
            out.append(EqSite(row, relative, line, None))

    def _emit_environment(
        text: str,
        match: re.Match[str],
        relative: str,
        line: int,
        out: list[EqSite],
        state: _Counter,
        end_index: dict[tuple[str, str], list[int]],
        line_offsets: list[int],
        *,
        alias: _EnvAlias | None = None,
    ) -> int:
        """Emit an environment's sites; returns the offset to resume scanning at.

        The body is consumed here rather than re-scanned by the outer loop: a
        `\\label` or `\\tag` inside it belongs to a row, not to the file.

        ``alias`` is set when the opening delimiter was written as a user macro
        rather than a literal `\\begin`; the environment it stands for behaves
        exactly as if it had been spelled out, closing at whichever comes first
        of the literal `\\end` and a closer alias for the same environment.
        """
        env = alias.env if alias is not None else match.group("env")
        star = alias.star if alias is not None else match.group("star")
        body_start = match.end()
        body_end = _find_env_end(end_index, env, star, body_start)
        if body_end < 0:
            return body_start
        body = text[body_start:body_end]
        rows = (
            _split_rows(body)
            if env in _NUMBERED_ROW_ENVS
            else [(0, body)]
        )
        for row_offset, row_text in rows:
            tag = _braced_argument(row_text, _TAG_OPEN_RE)
            label = _braced_argument(row_text, _LABEL_OPEN_RE)
            row_line = (
                line
                if env in _NUMBERED_SINGLE_ENVS
                else _row_line(line_offsets, body_start + row_offset, row_text)
            )
            if tag is not None:
                # A `\tag` prints its argument verbatim and leaves the counter
                # alone — verified by compile, for starred and unstarred forms
                # alike.
                out.append(EqSite(tag.strip(), relative, row_line, label))
                continue
            if star:
                continue
            if _NONUMBER_RE.search(row_text):
                continue
            if not row_text.strip():
                continue
            out.append(EqSite(state.next_number(), relative, row_line, label))
        return body_end

    walk(source_dir / main_tex, Path(main_tex).as_posix())
    return sites


def _eqna_letters(text: str, after: int, name: str) -> list[str]:
    """The sub-letters an `\\eqna` allocation places, in placement order.

    Placements live inside the display that follows the allocation; a later use
    of the same control sequence is an in-text citation of the equation, not a
    second placement. Falling back to a single unlettered site when the display
    carries no letter is defensive: real harvmac `\\eqna` always takes a letter
    at placement, and a phantom site can only make the gate refuse.
    """
    letters: list[str] = []
    open_pos = text.find("$$", after)
    if open_pos != -1 and open_pos - after < _EQNA_DISPLAY_WINDOW:
        close_pos = text.find("$$", open_pos + 2)
        if close_pos != -1:
            block = text[open_pos:close_pos]
            for letter in re.findall(rf"\\{re.escape(name)}\s*\{{?([a-z])\}}?", block):
                if letter not in letters:
                    letters.append(letter)
    return letters or [""]


# --- the verification gate ----------------------------------------------------


@dataclass(frozen=True)
class GateResult:
    """What the gate decided about one scan.

    ``verified`` maps cache; anything else is a refusal carrying the status the
    row should record and the message the caller raises.
    """

    verified: bool
    sites: tuple[EqSite, ...] = ()
    pdf_tag_count: int | None = None
    cause: str | None = None
    detail: str | None = None
    status: str | None = None


def verify_and_build(
    sites: list[EqSite], pdf_path: Path, *, paper_key: str
) -> GateResult:
    """Check a predicted sequence against the paper's own printed PDF.

    Four outcomes, per the indexing contract:

    - predicted sequence equals the PDF's filtered tag sequence (non-empty):
      verified, and the sites become the cached map.
    - the scan found nothing and the PDF shows no equation numbers either: an
      honestly empty map, verified.
    - the scan found nothing while the PDF prints numbers: the source uses a
      numbering idiom the scanner does not read — refused.
    - anything else (sequences differ, PDF absent or unreadable): refused.

    The predicted sequence is refused outright if it repeats a tag. The PDF side
    cannot repeat one (it is a strictly increasing subsequence by
    construction), so equality between the two forces a one-to-one pairing of
    sites to printed numbers — the property the whole design rests on.
    """
    predicted = [site.number for site in sites]
    duplicates = _first_duplicate(predicted)
    if duplicates is not None:
        return GateResult(
            verified=False,
            cause=CAUSE_DUPLICATE_TAGS,
            status=f"{STATUS_UNVERIFIED_PREFIX}{CAUSE_DUPLICATE_TAGS}",
            detail=(
                f"Equation indexing for {paper_key} could not be verified: the "
                f"source scan predicted the equation number '({duplicates})' more "
                "than once, so no site-to-number pairing is well defined. No "
                "equation map was cached. lit.extract_pdf_text reads the printed "
                "equation numbers from the PDF instead."
            ),
        )

    from .pdf_tags import extract_printed_tags

    printed = extract_printed_tags(pdf_path)
    if printed is None:
        return GateResult(
            verified=False,
            cause=CAUSE_PDF_MISSING,
            status=f"{STATUS_UNVERIFIED_PREFIX}{CAUSE_PDF_MISSING}",
            detail=(
                f"Equation indexing for {paper_key} requires the paper's PDF to "
                "verify the index, and none has been downloaded. Fetch it with "
                f"lit.fetch_paper(identifier={paper_key!r}, kind='pdf') and retry."
            ),
        )

    if predicted == printed:
        return GateResult(verified=True, sites=tuple(sites), pdf_tag_count=len(printed))

    if not predicted:
        return GateResult(
            verified=False,
            cause=CAUSE_SEQUENCE_MISMATCH,
            status=STATUS_UNSUPPORTED,
            pdf_tag_count=len(printed),
            detail=(
                f"Equation indexing for {paper_key} is unsupported: the PDF prints "
                f"{len(printed)} equation numbers, but no equation-numbering macros "
                "the indexer recognizes were found in the plain-TeX source. No "
                "equation map was cached. lit.extract_pdf_text reads the printed "
                "equation numbers from the PDF instead."
            ),
        )

    index, pred_tag, pdf_tag = _first_divergence(predicted, printed)
    return GateResult(
        verified=False,
        cause=CAUSE_SEQUENCE_MISMATCH,
        status=f"{STATUS_UNVERIFIED_PREFIX}{CAUSE_SEQUENCE_MISMATCH}",
        pdf_tag_count=len(printed),
        detail=(
            f"Equation indexing for {paper_key} could not be verified: the source "
            f"scan predicted {len(predicted)} numbered equations but the PDF prints "
            f"a different sequence (first divergence at #{index}: predicted "
            f"'({pred_tag})', PDF '({pdf_tag})'). No equation map was cached. "
            "lit.extract_pdf_text reads the printed equation numbers from the PDF "
            "instead."
        ),
    )


def _first_duplicate(tags: list[str]) -> str | None:
    seen: set[str] = set()
    for tag in tags:
        if tag in seen:
            return tag
        seen.add(tag)
    return None


def _first_divergence(
    predicted: list[str], printed: list[str]
) -> tuple[int, str, str]:
    """Where the two sequences first differ, with both sides' tag at that slot.

    A sequence that is a prefix of the other diverges at the shorter one's end;
    the missing side reports ``<none>`` so the message stays readable.
    """
    for index, (left, right) in enumerate(zip(predicted, printed)):
        if left != right:
            return index, left, right
    index = min(len(predicted), len(printed))
    left = predicted[index] if index < len(predicted) else "<none>"
    right = printed[index] if index < len(printed) else "<none>"
    return index, left, right
