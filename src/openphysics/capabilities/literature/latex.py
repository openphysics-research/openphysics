"""Equation-number resolution for literature source trees.

Two indexers serve one contract. A static source scan
(:mod:`plain_tex`) predicts a paper's printed equation numbers from its
source and is verified against the paper's own PDF (:mod:`pdf_tags`) before
anything is cached; it needs no engine and no macro packages, and it runs first
for every paper whatever its format. Where the scan does not verify, a
LaTeX-classified paper falls back to the compile probe below — a wrapper
compile that hooks amsmath's equation-number macros — which is what the LaTeX
capability is required for.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openphysics.errors import NotFoundError, OpenPhysicsError
from openphysics.oscompat.regular_files import ABSENT_ERRNOS, path_kind

from ..base import inspection_reason
from ..latex.tex_format import LATEX, PLAIN_TEX, classify_source
from .arxiv import find_main_tex
from .catalog import LiteratureCatalog
from .plain_tex import (
    SCANNER_VERSION,
    GateResult,
    ScanRefused,
    scan_equation_sites,
    verify_and_build,
)


# The values of the paper row's ``eq_index_status`` column, decided at fetch
# time (``fetch_source``'s eqmap prewarm) and re-decided by any later index
# build, then read back here when a resolution fails. ``compile_failed:`` and
# ``index_unverified:`` carry the first cause after the colon. These reach the
# agent verbatim, in paper renders and in the error text below.
EQ_INDEX_READY = "ready"
EQ_INDEX_NO_TEX_SOURCE = "no_tex_source"
EQ_INDEX_LATEX_UNAVAILABLE = "latex_unavailable"
EQ_INDEX_COMPILE_FAILED_PREFIX = "compile_failed:"
EQ_INDEX_FORMAT_UNKNOWN = "format_unknown"
EQ_INDEX_PLAIN_TEX_UNSUPPORTED = "plain_tex_index_unsupported"
EQ_INDEX_UNVERIFIED_PREFIX = "index_unverified:"
# A compile probe whose TeX run stopped before the end of the document — the
# 100-error cap, an emergency stop, a fatal error — indexed everything up to
# the stop and nothing after it. The map is served, marked partial with the
# horizon, so a lookup past it is answered with the horizon rather than as a
# miss.
EQ_INDEX_PARTIAL_PREFIX = "partial:"
# The one value that is not a property of the paper: an internal failure inside
# the index build. It carries no cause, because a Python message wearing the
# `compile_failed:` prefix is what sent a reader hunting for a TeX problem
# that did not exist. The diagnosis lives in the daemon log.
EQ_INDEX_INTERNAL_ERROR = "internal_error"

# How a served map was built. ``source_scan`` maps are PDF-verified; a
# ``latex_probe`` map is compiled but not PDF-checked.
INDEX_METHOD_SOURCE_SCAN = "source_scan"
INDEX_METHOD_LATEX_PROBE = "latex_probe"
# Pre-wired for Stage 2: the plain-TeX compile probe is the fallback tier a
# plain-TeX paper takes when the scan does not verify, and no indexer emits this
# value until that probe lands. Named here so the routing, the cache metadata,
# and the render carry one vocabulary rather than growing a value each.
INDEX_METHOD_PLAIN_TEX_PROBE = "plain_tex_probe"

# The standing fallback every indexing refusal closes on: whatever went wrong,
# the printed numbers are still readable off the compiled paper. One constant so
# a message that already carries it is recognizable as carrying it.
EXTRACT_PDF_ADVICE = (
    "lit.extract_pdf_text reads the printed equation numbers from the PDF instead."
)

PDF_FILENAME = "paper.pdf"

CACHE_FILENAME = ".eqmap.json"
# v3: wrapper-compile records. The probe is a preamble file `\input` *before* the
# paper's own source, which is compiled verbatim — so `\inputlineno` is the real
# original-source line for every file (main and `\input`ed sub-files alike) and
# `\currfilename` (from currfile) names the true file. A v1 cache held
# injected-copy lines; a v2 cache held un-shifted main lines but jobname-only file
# names (the shift never fired — `\currfilename` was undefined, so FILE was the
# extensionless jobname and the basename match missed). Both must rebuild. A v3
# cache carries no `source_hash`, so its freshness is unverifiable under the
# content gate; it rebuilds once.
#
# v5: adapter metadata. A cached map now records which indexer built it and
# whether it was verified against the paper's PDF, so a cache *hit* can report
# the same `index_method`/`verified` a fresh build does. Every v4 cache
# predates the scan adapter and is invalidated: a v4 map is a compile-probe map
# whose provenance the response can no longer state.
CACHE_VERSION = 5
PROBE_FILENAME = "_openphysics_eqprobe.tex"
# The equation-number probe, written into the compile's temp dir and `\input`
# ahead of the paper. Everything defers to `\AtBeginDocument` so it composes with
# the paper's own `\documentclass`/preamble. `currfile` (loaded defensively — a
# minimal TeX install lacks it) makes `\currfilename` name the true source file;
# without it, `FILE` degrades to the jobname but lines stay correct. The hook
# appends to amsmath's `\@eqnnum` / `\incr@eqnum` to log each numbered equation.
PROBE_BODY = r"""% --- OpenPhysics equation-number probe (auto-generated; do not edit) ---
\makeatletter
\IfFileExists{currfile.sty}{\RequirePackage{currfile}}{}%
\IfFileExists{etoolbox.sty}{\RequirePackage{etoolbox}}{}%
\AtBeginDocument{%
  \makeatletter
  \newwrite\openphysics@eqlog
  \immediate\openout\openphysics@eqlog=\jobname.eqmap
  \@ifundefined{currfilename}{\def\openphysics@currfile{\jobname}}{\def\openphysics@currfile{\currfilename}}%
  \@ifundefined{ifmeasuring@}{\newif\ifmeasuring@}{}%
  \def\openphysics@logeq{%
    \ifmeasuring@\else
      \immediate\write\openphysics@eqlog{NUM=\theequation\space FILE=\openphysics@currfile\space LINE=\the\inputlineno}%
    \fi}%
  \@ifundefined{apptocmd}{}{%
    \apptocmd{\@eqnnum}{\openphysics@logeq}{}{}%
    \@ifundefined{incr@eqnum}{}{\apptocmd{\incr@eqnum}{\openphysics@logeq}{}{}}%
  }%
  \makeatother
}
\makeatother
% --- end OpenPhysics probe ---
"""
EQMAP_LINE_RE = re.compile(r"^NUM=(?P<num>\S+)\s+FILE=(?P<file>\S+)\s+LINE=(?P<line>\d+)\s*$", re.MULTILINE)
NEWLABEL_RE = re.compile(r"\\newlabel\{(?P<label>[^}]+)\}\{\{(?P<number>[^}]*)\}\{(?P<page>[^}]*)\}")
# `\include{chap}` writes chap's labels to `chap.aux` and leaves `\@input{chap.aux}`
# in the main aux — so the main aux alone misses `\include`d labels.
AUX_INPUT_RE = re.compile(r"\\@input\{(?P<aux>[^}]+)\}")
# The two missing-file phrasings that reach the log: LaTeX's own
# ``File `x.sty' not found`` and a package's ``Cannot find the file x.def``.
#
# Restricted to TeX *installation* file types. An unrestricted match also fires on
# a missing figure (``File `fig.pdf' not found``) or a broken ``\input``
# (``...'x.tex' not found``) — faults in the paper's own tarball, not the local TeX
# install. Reporting those as missing packages inverts the diagnosis: no package
# supplies the author's figure, so "install the package" is advice that cannot work.
# `ldf`/`mld` are babel's language-definition and hyphenation-mapping files and
# `dbx` biblatex's data models — the same class as the `lgrenc.def` that motivated
# this check, and shipped by the same `texlive-lang*` packages. None can name an
# asset from the author's own tarball, so including them adds no false positives.
_TEX_INSTALL_SUFFIXES = r"sty|cls|def|fd|cfg|clo|bst|bbx|cbx|lbx|ldf|mld|dbx"
_MISSING_FILE_RE = re.compile(
    rf"(?:File [`'](?P<name>[^']+\.(?:{_TEX_INSTALL_SUFFIXES}))' not found"
    rf"|Cannot find the file (?P<name2>[\w./@+-]+\.(?:{_TEX_INSTALL_SUFFIXES})))"
)
# The complement: a file the compile could not find that no TeX install
# supplies — the author's own `\input`ed sub-file, figure, or macro file, absent
# from the e-print tarball. `\input{helper}` on a missing file reaches the log as
# ``File `helper.tex' not found`` (LaTeX supplies the default extension), and
# TeX's own primitive `\input helper` as ``I can't find file `helper'`` with no
# extension at all — so the name here is matched with or without a suffix.
# Without this the incomplete-archive case produced a bare "returned non-zero",
# which reads as a fault in the paper's macros.
_MISSING_SOURCE_FILE_RE = re.compile(
    r"(?:File [`'](?P<name>[^']+)' not found"
    r"|I can't find file [`'](?P<name2>[^']+)'"
    # The unquoted form runs into prose, so the name may not end on the `.` that
    # is the sentence's full stop — otherwise `lgrenc.def.` fails the
    # install-suffix test below and a package lands in the source bucket.
    r"|Cannot find the file (?P<name3>[\w./@+-]*[\w/@+-]))"
)
_TEX_INSTALL_SUFFIX_RE = re.compile(rf"\.(?:{_TEX_INSTALL_SUFFIXES})$")


_FIRST_CAUSE_CHARS = 200


def first_cause(exc: BaseException) -> str:
    """One-line, bounded rendering of a failure, for the stored status value.

    The status is read back in listings and error text, so it takes the first
    sentence-or-line of the message and caps it; a multi-paragraph LaTeX
    diagnostic is not a column value. An exception with no message degrades to
    its type name rather than an empty status.
    """
    return _bounded_cause(str(exc)) or type(exc).__name__


def _bounded_cause(message: str) -> str:
    """The first sentence-or-line of ``message``, capped, or ``""``.

    The same rule ``first_cause`` applies to an exception, over text that
    arrives as a string — a gate refusal's ``detail``, whose full form is a
    multi-sentence paragraph no embedded clause should carry whole.
    """
    collapsed = " ".join(message.split())
    head = re.split(r"(?<=[.!?])\s", collapsed, maxsplit=1)[0] if collapsed else ""
    if len(head) > _FIRST_CAUSE_CHARS:
        head = head[: _FIRST_CAUSE_CHARS - 1].rstrip() + "…"
    return head


class LatexError(OpenPhysicsError):
    """An indexing failure, optionally carrying the row status it settles.

    A refusal that already knows what the row should say (a gate refusal names
    the verification outcome, not a compile fault) attaches it as
    ``index_status``; anything else is recorded as a compile failure.

    An ``OpenPhysicsError`` because every one of these is a domain refusal the
    caller can act on — a paper the gate could not verify, a missing engine, an
    unparseable ``file_line``. The MCP write surface translates that hierarchy
    into its error envelope and the daemon into a 400, so the refusal reaches
    the agent as the rendered text it was written to be rather than as an
    unhandled exception.
    """

    def __init__(self, message: str, *, index_status: str | None = None) -> None:
        super().__init__(message)
        self.index_status = index_status


@dataclass(frozen=True)
class IndexMeta:
    """Which indexer produced a map, and what it can claim about it.

    Travels with the records from both the build path and the cache path, so a
    cache hit reports the same provenance the build that wrote it did.
    """

    adapter: str
    verified: bool
    compiled: bool = False
    scanner_version: int | None = None
    probe_version: int | None = None
    pdf_tag_count: int | None = None
    #: The input line at which the compile stopped early, and TeX's reason for
    #: stopping, when it did; ``None`` on a compile that reached the end of the
    #: document. Equations after the line are not in the map.
    stopped_at_line: int | None = None
    stop_reason: str | None = None

    @property
    def partial(self) -> bool:
        return self.stopped_at_line is not None

    def horizon(self) -> str:
        """The partial map's horizon as the agent reads it."""
        reason = f" ({self.stop_reason})" if self.stop_reason else ""
        return f"the compile stopped at input line {self.stopped_at_line}{reason}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "adapter": self.adapter,
            "verified": self.verified,
            "verified_against": "pdf_sequence" if self.verified else None,
            "scanner_version": self.scanner_version,
            "probe_version": self.probe_version,
            "pdf_tag_count": self.pdf_tag_count,
            "stopped_at_line": self.stopped_at_line,
            "stop_reason": self.stop_reason,
        }


@dataclass(frozen=True)
class EqRecord:
    number: str
    file: str
    line: int
    label: str | None = None
    page: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "file": self.file,
            "line": self.line,
            "label": self.label,
            "page": self.page,
        }


async def resolve_equation(
    catalog: LiteratureCatalog,
    paper_key: str,
    *,
    latex_argv: list[str] | Callable[[], list[str]],
    plain_tex_engine: Callable[[], str | None] | None = None,
    label: str | None = None,
    file_line: str | None = None,
) -> dict[str, Any]:
    """Resolve one equation reference to its printed number(s).

    ``latex_argv`` may be the engine command vector or a provider called for
    it. The provider is invoked only on the LaTeX compile-probe branch, so a
    paper the scan verifies — of any format — resolves with the LaTeX
    capability disabled, and a provider ``ValidationError`` still surfaces
    unwrapped for the papers that genuinely need an engine.

    ``plain_tex_engine`` resolves pdftex for the plain-TeX probe tier, and is
    likewise consulted only on the branch that needs it. ``None`` — or a
    provider returning ``None`` — leaves a plain-TeX scan refusal terminal,
    which is the behavior both on a host with no plain-TeX engine and under a
    disabled LaTeX capability.
    """
    if (label is None) == (file_line is None):
        raise LatexError("Exactly one of `label` or `file_line` must be provided.")
    paper = await catalog.find(paper_key)
    if paper is None:
        raise NotFoundError(f"No catalog entry for {paper_key!r}")
    if paper.tier != 2:
        raise LatexError(
            f"Paper {paper_key!r} is tier 1: its source has not been downloaded, so "
            "there is nothing to index equation numbers from. Download it with "
            f"lit.fetch_paper(identifier={paper_key!r}), or call lit.resolve_equation "
            "again with auto_promote=true to download it as part of this call."
        )
    folder = catalog.literature_dir / paper.folder
    source_dir = folder / "source"
    source_kind = path_kind(source_dir)
    if source_kind.error is not None:
        raise LatexError(
            f"The source directory at {str(source_dir)!r} could not be accessed "
            f"({inspection_reason(source_kind.error)})."
        ) from source_kind.error
    if not source_kind.is_dir:
        raise LatexError(f"No source directory at {source_dir}")
    main_tex = paper.main_tex
    recorded_status = paper.eq_index_status
    healed_main_tex = False
    if not main_tex:
        # The row can carry a NULL main_tex while source/ holds a usable .tex —
        # a paper fetched before the single-file classifier named plain-TeX
        # e-prints `main.tex`, then re-fetched. Re-run the detector and persist
        # what it finds, so the row heals instead of needing a manual
        # lit.update_paper.
        main_tex = find_main_tex(source_dir)
        if main_tex:
            await catalog.update_paper(
                paper.paper_key,
                main_tex=main_tex,
                audit_operation="paper_main_tex_recovered",
            )
            # The recorded status described a source tree with no indexable
            # file; that is no longer this paper's state, so it is not quoted
            # over whatever happens next, and the build below replaces it on
            # the row.
            recorded_status = None
            healed_main_tex = True
    if not main_tex:
        raise LatexError(
            f"Paper {paper_key!r} has a downloaded source tree but no .tex file in "
            "it that equation numbers can be indexed from"
            + _recorded_status_clause(recorded_status)
            + ". Name the file with lit.update_paper(identifier="
            f"{paper_key!r}, main_tex='<path under source/>') if the source does "
            f"contain one; {EXTRACT_PDF_ADVICE}"
        )

    try:
        records, cache_hit, built, meta = _load_or_build(
            source_dir=source_dir,
            main_tex=main_tex,
            cache_path=folder / CACHE_FILENAME,
            pdf_path=folder / PDF_FILENAME,
            latex_argv=latex_argv,
            plain_tex_engine=plain_tex_engine,
            paper_key=paper.paper_key,
        )
    except LatexError as exc:
        # Every build that settles a verdict records it, whether it settled on
        # success or failure. A build ran here by construction: a cache hit
        # cannot raise.
        await _record_index_status(
            catalog, paper.paper_key, _failure_status(exc)
        )
        clause = _recorded_status_clause(recorded_status)
        if not clause:
            raise
        # The clause is a diagnosis, so it goes where every other diagnosis
        # goes — ahead of the refusal's closing advice, through the one seam
        # `_with_probe_cause` inserts at. Appending it and then a second copy of
        # the advice is what printed the advice twice on a paper that carried a
        # recorded status *and* failed afresh.
        body, advice = _split_closing_advice(str(exc))
        raise LatexError(
            f"{body.rstrip('.')}{clause}. {advice or EXTRACT_PDF_ADVICE}"
        ) from exc
    if built:
        # Only a build writes: a cache-hit resolve re-verifies nothing, so it
        # has no verdict of its own to record and must not overwrite the one on
        # the row. A partial map records its horizon, so the paper renders say
        # where the index ends before an agent asks past it.
        await _record_index_status(
            catalog,
            paper.paper_key,
            f"{EQ_INDEX_PARTIAL_PREFIX}{meta.horizon()}" if meta.partial else EQ_INDEX_READY,
        )
    warnings = _diagnose(records, main_tex=main_tex, meta=meta)
    matched = _lookup(records, label=label, file_line=file_line)
    if not matched:
        available_files = sorted({item.file for item in records})
        message = f"No equation matched {label or file_line!r}. {len(records)} numbered equations indexed"
        # Joined and capped: on a large paper the raw list repr would inline
        # every .tex file in the source tree into agent text, unbounded.
        if available_files:
            shown = ", ".join(available_files[:5])
            more = (
                f" (+{len(available_files) - 5} more files)"
                if len(available_files) > 5
                else ""
            )
            message += f" across {shown}{more}."
        else:
            message += "."
        if meta.partial:
            # A miss on a partial map is as likely to be past the horizon as a
            # wrong label; the miss says so in the same breath rather than
            # leaving it to the warning block below.
            message += (
                f" The index is partial — {meta.horizon()} — so an equation after "
                "that line is not indexed rather than absent."
            )
        return {
            "records": [],
            "cache_hit": cache_hit,
            "compiled": meta.compiled,
            "index_method": meta.adapter,
            "verified": meta.verified,
            "available_count": len(records),
            "available_files": available_files,
            "warnings": warnings,
            "message": message,
        }
    return {
        "records": [record.to_dict() for record in matched],
        "cache_hit": cache_hit,
        "compiled": meta.compiled,
        "index_method": meta.adapter,
        "verified": meta.verified,
        "warnings": warnings,
    }


def _failure_status(exc: BaseException) -> str:
    """The row value for a build that failed.

    A gate refusal already carries its own status — it is a statement about
    verification, not about a compile that went wrong — so it is passed through;
    anything else is a compile failure and records its first cause.
    """
    status = getattr(exc, "index_status", None)
    if isinstance(status, str) and status:
        return status
    return f"{EQ_INDEX_COMPILE_FAILED_PREFIX}{first_cause(exc)}"


async def _record_index_status(
    catalog: LiteratureCatalog, paper_key: str, status: str
) -> None:
    """Persist the verdict an index build just settled.

    Every build that reaches a verdict writes it: a successful one replaces a
    stale failure (a paper that stopped indexing because a TeX file was missing
    starts indexing the moment it is installed, and the row must say so), and a
    failing one replaces a stale success. A cache-hit resolve settles nothing
    and never reaches here.

    Best-effort: the resolution the caller asked for has already succeeded or
    failed on its own terms, and a status write must not change that answer.
    """
    try:
        await catalog.update_paper(
            paper_key,
            eq_index_status=status,
            audit_operation="paper_main_tex_recovered",
        )
    except Exception:  # noqa: BLE001
        pass


def _recorded_status_clause(status: str | None) -> str:
    """Quote the equation-index status last recorded, as a parenthetical.

    Empty when the status is absent or ``ready``: there is nothing that explains
    the present failure, and a quoted ``'ready'`` would contradict it.

    ``internal_error`` is spelled out rather than quoted: the bare token would
    read as one more verdict about the paper, when it is the one status that
    says nothing about the paper at all.
    """
    if not status or status == EQ_INDEX_READY:
        return ""
    if status == EQ_INDEX_INTERNAL_ERROR:
        return (
            " (equation indexing for this paper was last recorded as an internal "
            "error during indexing — not a TeX problem)"
        )
    return f" (equation indexing for this paper was last recorded as {status!r})"


def _diagnose(records: list[EqRecord], *, main_tex: str, meta: "IndexMeta") -> list[str]:
    r"""Surface what a compiled map cannot tell the caller about itself.

    - No records after a fresh compile: the probe ran but logged nothing —
      typically a missing `etoolbox` (the amsmath hook never installs) or an
      amsmath-internals change. A paper with genuinely no numbered equations
      hits this too, so it is a warning, not an error.
    - Every record's file is the extensionless jobname: `currfile` did not take
      effect, so file attribution collapsed to the jobname. Lines are unaffected
      — `\inputlineno` reports the true line of whichever file TeX is reading —
      so a sub-file's equation carries the *main* file's name with its own real
      line, and only that pairing addresses it. A query naming the sub-file
      finds nothing; the stem-match fallback recovers a main-file query written
      with its real extension, not a different file's name.

    Both describe compile probes, so both are scoped to maps a compile built. A
    scan-built map was checked against the paper's PDF before it was cached and
    carries exact per-row filenames and lines; neither degradation can apply to
    it.

    The LaTeX probe additionally states the multi-row closing-line coordinate on
    every map it built, cache hit or fresh compile alike: amsmath numbers a
    display at the environment end, which is a property of the map rather than
    of the call that read it. It is not a degradation — the coordinate is
    correct — but a line range is the citation that covers the intended row.

    The plain-TeX probe's attribution is *always* the jobname — plain TeX has no
    file-name primitive to report — and its multi-row displays all report the
    display's closing line, so it says both plainly rather than presenting them
    as a degradation from something better.
    """
    warnings: list[str] = []
    if meta.adapter == INDEX_METHOD_PLAIN_TEX_PROBE:
        return [
            f"This map was built by compiling the paper under plain TeX. Plain TeX "
            f"reports no source filename, so every record names the main file "
            f"{main_tex!r} at its own true source line — an equation inside an "
            f"\\input sub-file is addressed as {main_tex}:<the sub-file's line>, "
            "not by the sub-file's name; and every row of a multi-row display "
            "reports the display's closing line. A line range covers the latter."
        ]
    if meta.adapter != INDEX_METHOD_LATEX_PROBE:
        return warnings
    warnings.append(
        "Every row of a multi-row display reports the display's closing line — "
        "amsmath issues the numbers at the environment end. Cite a line range "
        "to cover the intended row."
    )
    if meta.compiled and not records:
        warnings.append(
            "The LaTeX probe compiled but indexed no equations. If the paper has "
            "numbered equations, `etoolbox` may be missing (the amsmath hook did "
            "not install) or amsmath internals changed."
        )
    if meta.partial:
        warnings.append(
            f"This map is partial: {meta.horizon()}, so numbered equations after "
            f"that line are not indexed and cannot resolve here. {EXTRACT_PDF_ADVICE}"
        )
    jobname = Path(main_tex).stem
    if records and all(record.file == jobname for record in records):
        warnings.append(
            f"Equation file attribution is degraded to the jobname {jobname!r} "
            f"(`currfile` not available); lines remain each equation's own true "
            f"source line, but every record names {jobname!r}, so an equation in "
            f"an included file is addressed as {main_tex}:<its line in that file> "
            "rather than by that file's name."
        )
    return warnings


@dataclass(frozen=True)
class CompileStop:
    """Where and why a TeX run stopped before the end of the document."""

    reason: str
    line: int | None


# TeX's own ways of giving up mid-document. ``-interaction=nonstopmode`` runs
# past ordinary errors, so a non-zero exit alone says nothing about where the
# run ended; these three phrases do. The error cap is the common one: a display
# that loops on ``Missing $ inserted`` burns the 100 errors on its own line.
_COMPILE_STOP_PHRASES: tuple[tuple[str, str], ...] = (
    ("That makes 100 errors; please try again.", "TeX stopped after 100 errors"),
    ("! Emergency stop.", "TeX emergency stop"),
    ("Fatal error occurred", "fatal TeX error"),
)
_LOG_INPUT_LINE_RE = re.compile(r"^l\.(\d+)", re.MULTILINE)


def _compile_stop(log_text: str) -> CompileStop | None:
    """The early stop a log records, if any: TeX's reason and the last input
    line it reported before stopping. ``None`` for a run that reached the end
    of the document, however many errors it logged on the way."""
    hits = [
        (log_text.find(phrase), reason)
        for phrase, reason in _COMPILE_STOP_PHRASES
        if phrase in log_text
    ]
    if not hits:
        return None
    index, reason = min(hits)
    lines = [int(m.group(1)) for m in _LOG_INPUT_LINE_RE.finditer(log_text[:index])]
    if not lines:
        lines = [int(m.group(1)) for m in _LOG_INPUT_LINE_RE.finditer(log_text)]
    return CompileStop(reason=reason, line=lines[-1] if lines else None)


def _missing_files(log_text: str) -> list[str]:
    """The TeX files/packages the compile could not find, in log order.

    Reuses the LaTeX capability's own log parser rather than a second regex —
    the same errors the Editor's compile loop already surfaces. Two phrasings
    reach here: LaTeX's own ``File `x.sty' not found`` and a package's
    ``Cannot find the file x.def`` (e.g. textgreek on a missing Greek encoding).

    Returns bare filenames only. The raised message must not carry raw log lines
    or the compile's temp path, which is host-local and meaningless to an agent.

    ``parse_log`` unwraps TeX's hard wrap before parsing, so a long filename split
    mid-token across two log lines still arrives whole here rather than degrading
    silently to the bare "returned non-zero" this extraction exists to replace.
    """
    from ...capabilities.latex.log_check import parse_log

    names: list[str] = []
    for entry in parse_log(log_text).get("errors", []):
        message = str(entry.get("message", ""))
        # `-halt-on-error=0` means one error line can carry more than one missing
        # file; `finditer` reports them all rather than the first.
        for found in _MISSING_FILE_RE.finditer(message):
            name = (found.group("name") or found.group("name2") or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _missing_source_files(log_text: str) -> list[str]:
    """The paper's *own* files the compile could not find, in log order.

    The complement of :func:`_missing_files`: everything the log reports missing
    whose name is not a TeX-installation file type. These come from the e-print
    tarball, so installing packages cannot supply them — the distinction the
    caller's diagnostic turns on.
    """
    from ...capabilities.latex.log_check import parse_log

    names: list[str] = []
    for entry in parse_log(log_text).get("errors", []):
        message = str(entry.get("message", ""))
        for found in _MISSING_SOURCE_FILE_RE.finditer(message):
            name = (
                found.group("name") or found.group("name2") or found.group("name3") or ""
            ).strip()
            if not name or _TEX_INSTALL_SUFFIX_RE.search(name):
                continue
            if name not in names:
                names.append(name)
    return names


def _load_or_build(
    *,
    source_dir: Path,
    main_tex: str,
    cache_path: Path,
    pdf_path: Path,
    latex_argv: list[str] | Callable[[], list[str]],
    paper_key: str,
    plain_tex_engine: Callable[[], str | None] | None = None,
) -> tuple[list[EqRecord], bool, bool, IndexMeta]:
    """Serve or build this paper's equation map: ``(records, cache_hit, built, meta)``.

    Routing, in order:

    1. a fresh cache is served as it stands — no re-verification, no status write;
    2. otherwise the source scan runs and its prediction faces the PDF gate. A
       verified scan caches and returns here, whatever the paper's format, with
       no engine acquired and no LaTeX capability required;
    3. otherwise the paper's format decides the fallback. LaTeX gets the
       compile probe, exactly as before this routing existed. Plain TeX gets
       the pdftex probe, behind the same gate — and where no pdftex is
       available, the scan refusal stands as its terminal verdict. Both probes
       are TeX execution and both require the enabled LaTeX capability. An
       unclassifiable source refuses naming the ambiguity.
    """
    if _cache_fresh(source_dir, cache_path, main_tex, pdf_path):
        records, meta = _load_cache(cache_path)
        return records, True, False, meta

    scanned, refusal = _scan_and_verify(
        source_dir=source_dir,
        main_tex=main_tex,
        pdf_path=pdf_path,
        cache_path=cache_path,
        paper_key=paper_key,
    )
    if scanned is not None:
        return scanned

    text = _read_main_tex(source_dir, main_tex)
    tex_format = classify_source(text)
    if tex_format == PLAIN_TEX:
        probed, probe_cause = _probe_plain_tex(
            source_dir=source_dir,
            main_tex=main_tex,
            pdf_path=pdf_path,
            cache_path=cache_path,
            paper_key=paper_key,
            plain_tex_engine=plain_tex_engine,
        )
        if probed is not None:
            return probed
        raise _fallback_refusal(paper_key, tex_format, refusal, probe_cause)
    if tex_format != LATEX:
        raise _fallback_refusal(paper_key, tex_format, refusal)

    if callable(latex_argv):
        latex_argv = latex_argv()
    if not latex_argv or not os.path.isfile(Path(latex_argv[0])):
        raise LatexError(f"LaTeX executable not found: {latex_argv[0] if latex_argv else ''}")
    # Digest the inputs *before* the compile — these are the bytes the map is
    # built from. Hashing afterwards would stamp a tree edited mid-compile as
    # the compiled state and mark the resulting map fresh for source it never
    # saw; taken here, such an edit simply fails the next freshness check.
    source_hash = _source_digest(source_dir, main_tex)
    records, build_ok, missing, missing_source, stop = _build(
        source_dir, main_tex, latex_argv
    )
    if not build_ok:
        # Name what was missing: a bare "returned non-zero" sends the reader
        # hunting through the paper's own macros for a fault that is actually an
        # incomplete local TeX install.
        if missing:
            raise LatexError(
                f"LaTeX could not compile {main_tex!r}: missing TeX file(s) "
                f"{', '.join(missing)}. The paper compiles on arXiv against a full "
                "TeX Live; install the missing package(s) (TeX Live scheme-full "
                "covers the standard set) and retry."
            )
        if missing_source:
            raise LatexError(
                f"LaTeX could not compile {main_tex!r}: the file(s) "
                f"{', '.join(missing_source)} are referenced by the source but are "
                "not in it. They are the paper's own files, so the arXiv source "
                "archive is incomplete; no TeX install supplies them and no "
                "package installation makes this compile. lit.extract_pdf_text "
                "reads the printed equation numbers from the PDF."
            )
        raise LatexError(f"LaTeX returned non-zero on {main_tex!r}; refusing to cache an incomplete equation map.")
    # A run that stopped early still indexed everything before the stop. The
    # map is kept, stamped with its horizon, rather than refused: half an index
    # that says where it ends serves the agent; no index does not.
    meta = IndexMeta(
        adapter=INDEX_METHOD_LATEX_PROBE,
        verified=False,
        compiled=True,
        stopped_at_line=stop.line if stop is not None else None,
        stop_reason=stop.reason if stop is not None else None,
    )
    _save_cache(cache_path, records, source_hash=source_hash, meta=meta)
    return records, False, True, meta


def _read_main_tex(
    source_dir: Path, main_tex: str, *, error_type: type[Exception] = LatexError,
) -> str:
    main_path = source_dir / main_tex
    found = path_kind(main_path)
    try:
        if found.error is not None:
            raise found.error
        if found.is_file:
            return main_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if exc.errno not in ABSENT_ERRNOS:
            raise error_type(
                f"Main tex {main_tex!r} could not be accessed ({inspection_reason(exc)})."
            ) from exc
    raise error_type(f"Main tex {main_tex!r} not found under source/")


def _scan_and_verify(
    *,
    source_dir: Path,
    main_tex: str,
    pdf_path: Path,
    cache_path: Path,
    paper_key: str,
) -> tuple[tuple[list[EqRecord], bool, bool, IndexMeta] | None, GateResult | None]:
    """Run the source scan and its gate: ``(built_map | None, refusal | None)``.

    A built map is the whole answer. ``None`` means the scan did not verify and
    the caller falls through to the format's compile probe; the accompanying
    gate refusal, where there was one, carries the diagnostic the caller raises
    if no probe can run. A scan that refused on the *source* side (an
    unreadable tree, or a numbering scheme it will not guess at) never reached
    the gate and has no refusal to report.
    """
    try:
        sites = scan_equation_sites(source_dir, main_tex)
    except (ScanRefused, OSError):
        return None, None

    result = verify_and_build(sites, pdf_path, paper_key=paper_key)
    if not result.verified:
        return None, result

    # Digested before the map is written, for the same reason the compile path
    # digests before compiling.
    source_hash = _source_digest(source_dir, main_tex, pdf_path=pdf_path)
    records = [
        EqRecord(number=site.number, file=site.file, line=site.line, label=site.label)
        for site in result.sites
    ]
    meta = IndexMeta(
        adapter=INDEX_METHOD_SOURCE_SCAN,
        verified=True,
        compiled=False,
        scanner_version=SCANNER_VERSION,
        pdf_tag_count=result.pdf_tag_count,
    )
    _save_cache(cache_path, records, source_hash=source_hash, meta=meta)
    return (records, False, True, meta), None


def _probe_plain_tex(
    *,
    source_dir: Path,
    main_tex: str,
    pdf_path: Path,
    cache_path: Path,
    paper_key: str,
    plain_tex_engine: Callable[[], str | None] | None,
) -> tuple[tuple[list[EqRecord], bool, bool, IndexMeta] | None, str | None]:
    """Run the plain-TeX compile probe behind the gate: ``(built_map | None, cause | None)``.

    A ``None`` map means this tier could not answer — no engine was available,
    the compile produced nothing usable, or the probe's own sequence failed the
    gate — and the caller falls back to the scan's refusal, which is the honest
    verdict when nothing verified. As on the scan side, an unverified map is
    never cached and never served.

    The accompanying cause is set only where the probe actually *ran* and still
    did not settle the paper. It names that second failure so a caller looking
    at two refusals is not left to guess whether the probe was skipped or tried;
    where no engine was available the probe never ran and there is no second
    failure to report.
    """
    if plain_tex_engine is None:
        return None, None
    if not os.path.isfile(pdf_path):
        # Nothing to verify against, so the compile could not settle anything.
        # The scan's refusal already names the PDF and the one call that fetches
        # it; spending a full engine run to arrive at the same message is waste.
        return None, None
    engine = plain_tex_engine()
    if not engine:
        return None, None

    from .plain_tex_probe import PROBE_VERSION, ProbeFailed, probe_equation_sites

    try:
        sites = probe_equation_sites(source_dir, main_tex, engine)
    except (ProbeFailed, OSError) as exc:
        return None, first_cause(exc)

    result = verify_and_build(sites, pdf_path, paper_key=paper_key)
    if not result.verified:
        return None, _gate_substance(result) or result.cause

    source_hash = _source_digest(source_dir, main_tex, pdf_path=pdf_path)
    records = [
        EqRecord(number=site.number, file=site.file, line=site.line, label=site.label)
        for site in result.sites
    ]
    meta = IndexMeta(
        adapter=INDEX_METHOD_PLAIN_TEX_PROBE,
        verified=True,
        compiled=True,
        probe_version=PROBE_VERSION,
        pdf_tag_count=result.pdf_tag_count,
    )
    _save_cache(cache_path, records, source_hash=source_hash, meta=meta)
    return records, False, True, meta


def _gate_substance(refusal: GateResult) -> str:
    """The substance of a gate refusal against the *probe's* sequence, bounded.

    Every gate detail opens ``Equation indexing for <key> <verdict>:`` before
    saying what actually happened. Quoted inside another refusal about the same
    paper that preamble is repeated framing, so only what follows it is kept.

    The gate is shared with the scan tier and words its verdict for that caller,
    so the predicting side is re-attributed to the probe that actually ran here.
    """
    detail = refusal.detail or ""
    _, sep, substance = detail.partition(": ")
    substance = substance if sep else detail
    return _bounded_cause(substance.replace("the source scan predicted", "it predicted"))


def _split_closing_advice(detail: str) -> tuple[str, str]:
    """A refusal's body and its closing advice sentence.

    Every refusal here ends by naming what to do instead — fetch the PDF, read
    the printed numbers, install the package. Whatever else a caller wants to add
    is a diagnosis, and a diagnosis belongs with the failure rather than after
    the remedy. This is the one place that decides where the seam is, so both
    callers insert at the same point.

    The advice is empty when the message is a single sentence with nothing to
    insert ahead of.
    """
    body, separator, advice = detail.rstrip().rpartition(". ")
    if not separator:
        return detail.rstrip(), ""
    return body, advice


def _with_probe_cause(detail: str, probe_cause: str | None) -> str:
    """Fold the probe's own failure into a refusal, ahead of its closing advice."""
    if not probe_cause:
        return detail
    stop = "" if probe_cause.rstrip()[-1:] in ".!?" else "."
    clause = f"A compile-probe attempt also failed to verify: {probe_cause}{stop}"
    body, advice = _split_closing_advice(detail)
    if not advice:
        return f"{body} {clause}"
    return f"{body}. {clause} {advice}"


def _fallback_refusal(
    paper_key: str,
    tex_format: str,
    refusal: GateResult | None,
    probe_cause: str | None = None,
) -> LatexError:
    """The terminal refusal for a paper no tier could index.

    For plain TeX that means the scan did not verify and the compile probe
    could not either — or could not run, on a host with no available pdftex.
    The gate's own diagnostic is the honest one to raise. An unclassifiable
    source never had an indexer to choose in the first place.

    Where the probe *ran* and still did not settle the paper, ``probe_cause``
    names that second failure: two tiers were spent, and a reader shown only the
    scan's verdict would take the probe for un-run.
    """
    if tex_format == PLAIN_TEX:
        if refusal is not None and refusal.detail:
            return LatexError(
                _with_probe_cause(refusal.detail, probe_cause),
                index_status=refusal.status,
            )
        return LatexError(
            _with_probe_cause(
                f"Equation indexing for {paper_key} is unsupported: the plain-TeX "
                "source uses a numbering scheme the indexer does not recognize. No "
                f"equation map was cached. {EXTRACT_PDF_ADVICE}",
                probe_cause,
            ),
            index_status=EQ_INDEX_PLAIN_TEX_UNSUPPORTED,
        )
    return LatexError(
        f"The main TeX file of {paper_key} could not be classified as LaTeX or "
        "plain TeX, so no equation indexer applies. If a different file is the "
        f"paper's real root, set it with lit.update_paper(identifier={paper_key!r}"
        f", main_tex='<path under source/>'); {EXTRACT_PDF_ADVICE}",
        index_status=EQ_INDEX_FORMAT_UNKNOWN,
    )


def _source_digest(
    source_dir: Path, main_tex: str, *, pdf_path: Path | None = None
) -> str | None:
    """A content hash of the map's inputs: every ``*.tex`` under the tree, plus
    which file was compiled as the main one.

    Ordered by POSIX-normalized relative path and framed with the path and the
    byte length, so neither a rename nor a byte moving across a file boundary
    can collide. ``main_tex`` participates because the eqmap is the numbering
    *that* compile produced; a different main file is a different map over the
    same bytes. ``None`` when the tree cannot be read — the caller must then
    rebuild rather than trust an unverifiable cache.

    ``pdf_path`` participates for a scan-built map: that map is a claim about
    the PDF it was verified against as much as about the source, so a replaced
    PDF invalidates it.
    """
    if not os.path.isdir(source_dir):
        # `rglob` on a missing tree yields nothing rather than raising, which
        # would hash to a perfectly valid-looking digest for no source at all.
        return None
    digest = hashlib.sha256()
    digest.update(f"main:{Path(main_tex).as_posix()}\n".encode("utf-8"))
    try:
        tex_files = sorted(
            source_dir.rglob("*.tex"),
            key=lambda path: path.relative_to(source_dir).as_posix(),
        )
        for tex in tex_files:
            payload = tex.read_bytes()
            relative = tex.relative_to(source_dir).as_posix()
            digest.update(f"file:{relative}:{len(payload)}\n".encode("utf-8"))
            digest.update(payload)
        if pdf_path is not None:
            pdf_bytes = pdf_path.read_bytes() if os.path.isfile(pdf_path) else b""
            digest.update(f"pdf:{len(pdf_bytes)}\n".encode("utf-8"))
            digest.update(pdf_bytes)
    except (OSError, ValueError):
        return None
    return digest.hexdigest()


def _cache_fresh(
    source_dir: Path, cache_path: Path, main_tex: str, pdf_path: Path | None = None
) -> bool:
    """Whether the cached eqmap still describes this source tree.

    Gated on the source **content hash**, not on mtimes. A re-fetched e-print
    carries the archive's own timestamps, which can be *older* than an existing
    cache, so an mtime comparison would serve a stale eqmap for a source tree
    that had genuinely changed — the failure mtime cannot see. The hash answers
    the actual question ("are these the bytes the map was built from") and
    costs one read of the tree's ``*.tex`` files, which the compile it guards
    would read many times over.

    A scan-built map records a digest that covers the PDF too, so the hash is
    recomputed under the same rule the cache was written with — read off the
    cache's own metadata rather than guessed from the caller.

    Also invalidates on a cache-version bump — pre-v3 caches held wrong lines
    (v1 injected-copy lines; v2 un-shifted but jobname-only file names), and v4
    caches carry no adapter metadata — and on a cache with no recorded digest,
    which is any cache written before this gate.
    """
    if not os.path.isfile(cache_path):
        return False
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if data.get("version") != CACHE_VERSION:
        return False
    recorded = data.get("source_hash")
    if not isinstance(recorded, str) or not recorded:
        return False
    meta = _meta_from_cache(data)
    if meta.scanner_version is not None and meta.scanner_version != SCANNER_VERSION:
        # A grammar change can alter a prediction, so maps built by an older
        # scanner are rebuilt (and re-verified) rather than served.
        return False
    if meta.probe_version is not None:
        from .plain_tex_probe import PROBE_VERSION

        if meta.probe_version != PROBE_VERSION:
            # A wrapper change can alter what the probe captures, for the same
            # reason a grammar change can alter what the scanner predicts.
            return False
    # A gate-verified map is a claim about the PDF it was verified against as
    # much as about the source, whichever adapter built it, so a replaced PDF
    # invalidates it. An unverified compile-probe map never consulted one.
    covers_pdf = meta.verified
    current = _source_digest(
        source_dir, main_tex, pdf_path=pdf_path if covers_pdf else None
    )
    return current is not None and current == recorded


def _meta_from_cache(data: dict[str, Any]) -> IndexMeta:
    """The adapter metadata a cache records, defaulting to the compile probe.

    A v5 cache always carries it. The default keeps the reader total rather than
    raising on a hand-edited file: a map with no stated adapter is a compile-probe
    map, which is what every map was before the scan existed.
    """
    raw = data.get("metadata")
    if not isinstance(raw, dict):
        return IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False)
    adapter = str(raw.get("adapter") or INDEX_METHOD_LATEX_PROBE)
    scanner_version = raw.get("scanner_version")
    probe_version = raw.get("probe_version")
    pdf_tag_count = raw.get("pdf_tag_count")
    stopped_at_line = raw.get("stopped_at_line")
    stop_reason = raw.get("stop_reason")
    return IndexMeta(
        adapter=adapter,
        verified=bool(raw.get("verified")),
        compiled=False,
        scanner_version=scanner_version if isinstance(scanner_version, int) else None,
        probe_version=probe_version if isinstance(probe_version, int) else None,
        pdf_tag_count=pdf_tag_count if isinstance(pdf_tag_count, int) else None,
        stopped_at_line=(
            stopped_at_line
            if isinstance(stopped_at_line, int) and not isinstance(stopped_at_line, bool)
            else None
        ),
        stop_reason=stop_reason if isinstance(stop_reason, str) and stop_reason else None,
    )


def _load_cache(cache_path: Path) -> tuple[list[EqRecord], IndexMeta]:
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    records = [
        EqRecord(
            number=str(item["number"]),
            file=str(item["file"]),
            line=int(item["line"]),
            label=item.get("label"),
            page=item.get("page"),
        )
        for item in data.get("records", [])
    ]
    return records, _meta_from_cache(data)


def _save_cache(
    cache_path: Path,
    records: list[EqRecord],
    *,
    source_hash: str | None,
    meta: IndexMeta,
) -> None:
    cache_path.write_text(
        json.dumps(
            {
                "version": CACHE_VERSION,
                "source_hash": source_hash,
                "metadata": meta.to_dict(),
                "records": [record.to_dict() for record in records],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _build(
    source_dir: Path,
    main_tex: str,
    latex_argv: list[str],
) -> tuple[list[EqRecord], bool, list[str], list[str], CompileStop | None]:
    """Compile the paper under the probe:
    ``(records, ok, missing, missing_source, stop)``.

    ``missing`` names the TeX-installation files the compile could not find and
    ``missing_source`` the paper's own files it could not find (both empty on
    success). ``stop`` is where TeX gave up before the end of the document, when
    it did: the records before it are good and nothing after it exists, which
    a non-zero exit alone does not say — nonstopmode exits non-zero on any
    error, including the harmless ones a run completes past. All three are
    extracted inside the temp-dir scope below, because the log is deleted with
    the work tree when this function returns.
    """
    _read_main_tex(source_dir, main_tex)
    with tempfile.TemporaryDirectory(prefix="openphysics-eqmap-") as tmp:
        work = Path(tmp)
        shutil.copytree(source_dir, work, dirs_exist_ok=True)
        # Wrapper compile: write the probe as its own preamble file and `\input`
        # it *before* the paper's source, which is compiled verbatim. No source
        # file is rewritten, so `\inputlineno` is the true original-source line
        # for every file — no offset to undo, and `\currfilename` (currfile)
        # names each real source file. `-jobname` keeps the eqmap/aux stable
        # regardless of the paper's own filename.
        (work / PROBE_FILENAME).write_text(PROBE_BODY, encoding="utf-8")
        jobname = Path(main_tex).stem
        probe_stem = Path(PROBE_FILENAME).stem
        # Every LaTeX invocation passes `-no-shell-escape` to refuse
        # `\write18` / `\immediate\write18` shell-out from the paper's tex
        # source. The probe does not use shell-escape.
        cmd = [
            *latex_argv,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error=0",
            "-draftmode",
            f"-jobname={jobname}",
            rf"\input{{{probe_stem}}}\input{{{main_tex}}}",
        ]
        # When the main tex lives in a subdirectory and `\input`s a sibling by
        # bare name (`\input{helper}`), TeX resolves it relative to cwd (the work
        # root), not the inputting file's dir. The main tex's dir leads
        # `TEXINPUTS` so those siblings resolve, and the shipped TeX tree trails
        # it so a paper needing a package the user lacks still compiles.
        from ..child_env import child_environment
        from ..tex_inputs import apply_texinputs

        env = apply_texinputs(child_environment(), (work / main_tex).parent)
        last_returncode = 0
        for _ in range(2):
            try:
                # A paper build is noninteractive and may run in the stdio MCP
                # process; its child must not inherit the JSON-RPC input pipe.
                proc = subprocess.run(
                    cmd,
                    cwd=work,
                    check=False,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=180,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise LatexError(f"LaTeX timed out (>180s) on {main_tex!r}") from exc
            last_returncode = proc.returncode
        eq_records = _parse_eqmap(work / f"{jobname}.eqmap")
        labels = _parse_aux_labels(work / f"{jobname}.aux", work)
        # Extract the missing-file diagnostic *here*, inside the tempdir's scope:
        # the whole work tree (log included) is deleted when this block exits, so
        # the caller's raise site can no longer read it. Filenames only travel out.
        missing: list[str] = []
        missing_source: list[str] = []
        stop: CompileStop | None = None
        log_path = work / f"{jobname}.log"
        if last_returncode != 0 and os.path.isfile(log_path):
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            missing = _missing_files(log_text)
            missing_source = _missing_source_files(log_text)
            stop = _compile_stop(log_text)
    records = _merge(eq_records, labels)
    ok = not (last_returncode != 0 and len(records) == 0)
    return records, ok, missing, missing_source, stop


def _parse_eqmap(path: Path) -> list[tuple[str, str, int]]:
    if not os.path.isfile(path):
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    out: list[tuple[str, str, int]] = []
    for match in EQMAP_LINE_RE.finditer(text):
        out.append((match.group("num"), match.group("file"), int(match.group("line"))))
    return out


def _parse_aux_labels(
    path: Path, root: Path, _seen: set[Path] | None = None
) -> dict[str, tuple[str, str]]:
    if not os.path.isfile(path):
        return {}
    seen = _seen if _seen is not None else set()
    resolved = Path(os.path.realpath(path))
    if resolved in seen:  # guard against a cyclic \@input chain
        return {}
    seen.add(resolved)
    text = path.read_text(encoding="utf-8", errors="replace")
    labels: dict[str, tuple[str, str]] = {
        match.group("label"): (match.group("number"), match.group("page"))
        for match in NEWLABEL_RE.finditer(text)
    }
    # Follow `\@input{chap.aux}` pointers so `\include`d labels are collected too;
    # the main aux's own labels take precedence on a collision (set first).
    # The aux is produced by an untrusted paper, which can write arbitrary
    # `\@input{...}` lines into it (`\immediate\write\@mainaux`), so an escaping
    # or absolute target is silently skipped — never read outside the compile
    # `root` (the hostile-source posture, on the aux side-channel).
    root_resolved = Path(os.path.realpath(root))
    for match in AUX_INPUT_RE.finditer(text):
        child = Path(os.path.realpath(path.parent / match.group("aux")))
        if not child.is_relative_to(root_resolved):
            continue
        for label, value in _parse_aux_labels(child, root, seen).items():
            labels.setdefault(label, value)
    return labels


def _merge(eq_records: list[tuple[str, str, int]], labels: dict[str, tuple[str, str]]) -> list[EqRecord]:
    label_by_number: dict[str, str] = {}
    page_by_number: dict[str, str] = {}
    for label, (number, page) in labels.items():
        label_by_number.setdefault(number, label)
        page_by_number.setdefault(number, page)
    return [
        EqRecord(number=number, file=file, line=line, label=label_by_number.get(number), page=page_by_number.get(number))
        for number, file, line in eq_records
    ]


def _lookup(records: list[EqRecord], *, label: str | None, file_line: str | None) -> list[EqRecord]:
    if label is not None:
        return [record for record in records if record.label == label]
    assert file_line is not None
    if ":" not in file_line:
        raise LatexError(f"file_line must be 'path:line' or 'path:lo-hi', got {file_line!r}")
    path_part, _, line_part = file_line.rpartition(":")
    lo, hi = _parse_line_span(line_part, file_line)
    target_basename = Path(path_part).name
    target_stem = Path(path_part).stem
    # Prefer the most specific file match and stop: an exact path wins over a
    # basename match, which wins over a stem match. The looser tiers are
    # last-resort fallbacks — basename for a path-qualified query against a
    # bare-name record, stem for a `main.tex`-style query against a jobname-only
    # record (`currfile` absent, or a plain-TeX probe). The stem tier recovers
    # the *main* file's own name and nothing else: a jobname-only map addresses
    # an included file's equation under the main file's name at that equation's
    # real line, so a query naming the included file matches no tier and
    # correctly returns nothing. Only if no tighter tier matched does the next
    # apply, so `chapters/intro.tex:N` never silently pulls
    # `appendix/intro.tex`.
    candidates = [r for r in records if r.file == path_part]
    if not candidates:
        candidates = [r for r in records if Path(r.file).name == target_basename]
    if not candidates:
        candidates = [r for r in records if Path(r.file).stem == target_stem]
    # Every equation whose (original-source) line falls in [lo, hi], in source
    # order. A bare `N` is the width-1 span N-N; an empty result is a valid
    # answer (no numbered equation on those lines).
    return [record for record in candidates if lo <= record.line <= hi]


def _parse_line_span(line_part: str, file_line: str) -> tuple[int, int]:
    """Parse the line component: a single `12` or an inclusive range `10-15`."""
    if "-" in line_part:
        lo_str, _, hi_str = line_part.partition("-")
        try:
            lo, hi = int(lo_str), int(hi_str)
        except ValueError as exc:
            raise LatexError(f"file_line range must be 'lo-hi' integers: {file_line!r}") from exc
        if lo > hi:
            lo, hi = hi, lo
        return lo, hi
    try:
        line = int(line_part)
    except ValueError as exc:
        raise LatexError(f"file_line line component is not an integer or range: {file_line!r}") from exc
    return line, line
