"""Deterministic citation linter for the review class.

Audits each ``paper_references`` entry on graph nodes against its cited source by
**line anchor** — no LaTeX compilation, no ``main_tex`` (so it works on harvmac
and plain-text sources alike, unlike ``lit.resolve_equation``). For an entry
``paperKEY:fileName:lineNumber[:eqLabel]`` it checks the paper is registered, the
file exists under the paper's ``source/`` projection, the line (single or ``lo-hi``
range) is in bounds, and — when an ``eqLabel`` is given — the label appears as a
source token within a small window of the cited line. The headline signal is
**citation drift**: an eqLabel that sits far from the line it is cited at (the
recurring class). Warn-don't-reject throughout — matching
the malformed-``paper_references`` behavior at the node-write boundary.
"""

from __future__ import annotations

import os
import re
from itertools import islice
from pathlib import Path
from typing import Any

from openphysics.common import (
    PAPER_REFERENCE_READINGS_LOOKED_UP,
    PaperReferenceReading,
    paper_reference_readings,
)
from openphysics.errors import NotFoundError, ValidationError
from openphysics.oscompat.regular_files import ABSENT_ERRNOS, path_kind

from ..base import inspection_reason

DEFAULT_WINDOW = 8

# Characters that can appear inside a LaTeX label/macro name. A label match must
# not be flanked by one of these, so `QS` does not match inside `QSQS`. Kept as a
# regex class body (used inside lookbehind/lookahead). `.` is deliberately included:
# labels commonly contain it (`eq:2.3`), so excluding it would let `eq:foo` match
# inside `eq:foo.bar` (a false-clean — the dangerous direction). The cost is that a
# label trailed by a bare period in prose ("see eq:foo.") fails to match and may
# over-report drift — the safe direction for a warn-don't-reject tool.
_LABEL_CHAR = r"A-Za-z0-9:_.\-"

# A cited line carrying nothing citable: a display's closing scaffolding, an
# equation-number macro, a lone brace, or nothing at all. A line-only reference
# has no label to check, so the only thing left to notice is that it points at a
# line no claim can rest on — the closing-brace class of miss
# (`\end{align}` of the wrong correlator). Deliberately narrow: a false
# warning on a good citation costs more than a miss, and a reference landing on
# the wrong *prose* line is uncatchable by any line-shape rule.
_SCAFFOLDING_LINE_RE = re.compile(
    r"^\s*(?:(?:\\end\{[^}]*\}|\\eqno(?:\{[^{}]*\})?|[{}])\s*)*$"
)


def _is_scaffolding_span(lines: list[str], lo: int, hi: int) -> bool:
    """Whether every line of the cited span is pure scaffolding.

    A range spanning real content is on target wherever its ends fall, so the
    whole span has to be empty of substance before the citation is doubted.
    """
    return all(_SCAFFOLDING_LINE_RE.match(line) for line in lines[lo - 1 : hi])


def _label_token(eq: str) -> re.Pattern[str]:
    """Boundary-guarded matcher for an eqLabel token.

    The right lookahead rejects a label matched inside a longer token (`\\QS`
    inside `\\QSQS`, `QS` inside `QSQS`). The left boundary is a lookbehind on the
    same char class — EXCEPT for a label that starts with a backslash: a TeX macro
    name cannot extend leftward past its own `\\`, so the backslash IS the left
    boundary. At the canonical harvmac definition site `\\eqn\\defour`, the char
    left of `\\defour` is `n` (a label char), which the lookbehind would wrongly
    treat as extending the token — rejecting the label at the exact line it is
    cited at. So drop the left lookbehind for a backslash-label.
    """
    esc = re.escape(eq)
    if eq.startswith("\\"):
        return re.compile(rf"{esc}(?![{_LABEL_CHAR}])")
    return re.compile(rf"(?<![{_LABEL_CHAR}]){esc}(?![{_LABEL_CHAR}])")


#: More digits than this in a line field name no line of any source file.
_MAX_LINE_DIGITS = 15


def _line_span(line_part: str) -> tuple[int, int] | None:
    """Parse the line field: a single ``12`` or an inclusive range ``10-15``.

    None where a bound has more than ``_MAX_LINE_DIGITS`` digits: such a field
    is out of range, and is not converted."""
    lo, _, hi = line_part.partition("-")
    hi = hi or lo
    if len(lo) > _MAX_LINE_DIGITS or len(hi) > _MAX_LINE_DIGITS:
        return None
    return int(lo), int(hi)


def _read_source_lines(source_path: Path) -> list[str] | OSError | None:
    found = path_kind(source_path)
    if found.error is not None:
        return found.error
    if not found.is_file:
        return None
    try:
        return source_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return None if exc.errno in ABSENT_ERRNOS else exc


async def check_citations(
    store: Any,
    catalog: Any,
    *,
    window: int = DEFAULT_WINDOW,
    label: str | None = None,
) -> dict[str, Any]:
    """Audit ``paper_references`` across graph nodes against their cited sources.

    Scans every stable node and open prenode carrying ``paper_references`` (or the
    one named by ``label``). Returns a report mirroring
    ``LiteratureCatalog.check_consistency``: an ``ok`` flag, categorized issue
    lists, and a ``summary``. Every entry is source-checked except that an entry
    with no ``eqLabel`` is line-anchor-only (no label to verify) and is reported as
    ``unverified_no_eqlabel`` rather than flagged. A line-only entry whose cited
    span is pure LaTeX scaffolding is additionally listed in
    ``line_only_on_scaffolding`` — the one off-target shape a line anchor alone
    can betray. Neither list enters ``issue_total``, so neither clears ``ok``.
    Read-only.

    Two distinct eqLabel failures are reported separately: ``drift`` — the label
    appears in the file but outside the window around the cited line (the
    citation-drift signal, a wrong line anchor) — and ``label_not_in_source`` — the
    label does not appear anywhere in the file (a different defect, e.g. a
    printed equation number that never appears as a source token, violating the
    ``\\label{...}`` citation form).
    """
    report: dict[str, Any] = {
        "ok": True,
        "drift": [],
        "label_not_in_source": [],
        "unresolved_paper": [],
        "missing_source_file": [],
        "inaccessible_paths": [],
        "line_out_of_range": [],
        "malformed": [],
        "unverified_no_eqlabel": [],
        "line_only_on_scaffolding": [],
        "checked": 0,
        "summary": "",
    }

    all_nodes = store.list_nodes()
    if label is not None:
        # A prenode stores under its `draft:<STEM>` handle; `draft:` is the
        # documented way to address one everywhere else, so normalize that form
        # (only when it IS a draft label — the helper coerces any input to a draft
        # handle, which would break plain stable-label scoping). An explicit scope
        # is honored even for a husk — the user asked for that specific node.
        scope_label = (
            store._normalize_draft_handle(label)
            if store._is_draft_label(label)
            else label
        )
        nodes = [node for node in all_nodes if node.label == scope_label]
        if not nodes:
            # A typo'd scope must not read as a clean report (cf. store.get_node,
            # which raises on an unknown label) — surface it, don't false-clean.
            raise NotFoundError(f"No node with label {label!r}.")
    else:
        # Unscoped sweep: exclude superseded prenode husks (resolved/abandoned
        # drafts). Their citations were promoted to the stable node, so linting
        # them double-reports every issue. Mirrors the husk-invisibility rule
        # get_nodes_by_status / the prenode queue already apply — list_nodes() does
        # not.
        husks = store.husk_prenode_labels()
        nodes = [node for node in all_nodes if node.label not in husks]

    # Cache resolved papers + read source files across entries (a node commonly
    # cites the same paper/file many times).
    paper_cache: dict[str, Any] = {}
    lines_cache: dict[Path, list[str] | OSError | None] = {}

    async def registered(paper_key: str) -> Any:
        # A key the catalogue refuses as no identifier names no registered paper.
        if paper_key not in paper_cache:
            try:
                paper_cache[paper_key] = await catalog.find(paper_key)
            except ValidationError:
                paper_cache[paper_key] = None
        return paper_cache[paper_key]

    for node in nodes:
        for raw in node.paper_references or []:
            # The first reading whose key is a registered paper, of the string's
            # first PAPER_REFERENCE_READINGS_LOOKED_UP; the first reading where
            # none is.
            first: PaperReferenceReading | None = None
            reading: PaperReferenceReading | None = None
            paper = None
            for candidate in islice(
                paper_reference_readings(str(raw).strip()),
                PAPER_REFERENCE_READINGS_LOOKED_UP,
            ):
                if first is None:
                    first = candidate
                paper = await registered(candidate.paper_key)
                if paper is not None:
                    reading = candidate
                    break
            if first is None:
                report["malformed"].append({"node": node.label, "reference": raw})
                continue
            report["checked"] += 1
            if reading is None:
                reading = first
            paper_key = reading.paper_key
            file_name = reading.file
            span = _line_span(reading.line)
            eq = reading.eq_label

            if paper is None or not paper.folder:
                report["unresolved_paper"].append(
                    {"node": node.label, "reference": raw, "paper_key": paper_key}
                )
                continue

            # The canonical file component is bare, as the file sits in the
            # source tree (`main.tex`). An emitter that wrote the projection path
            # instead (`source/main.tex`) named the same file, so one leading
            # `source/` segment resolves rather than reporting a missing file.
            file_name = file_name.removeprefix("source/")
            source_root = Path(os.path.realpath(catalog.literature_dir / paper.folder / "source"))
            source_path = Path(os.path.realpath(source_root / file_name))
            # Containment: the `file` field is agent-supplied and only excludes
            # colons, so it can carry `../`. Reject a path that escapes the paper's
            # own source/ tree (mirrors capability._resolve_literature_path) — treat
            # it as a missing source file, never read outside the sandbox.
            if not source_path.is_relative_to(source_root):
                report["missing_source_file"].append(
                    {"node": node.label, "reference": raw, "file": file_name}
                )
                continue
            if source_path not in lines_cache:
                lines_cache[source_path] = _read_source_lines(source_path)
            lines = lines_cache[source_path]
            if isinstance(lines, OSError):
                report["inaccessible_paths"].append(
                    f"The source for `{node.label}` ({raw}) could not be accessed "
                    f"({inspection_reason(lines)})."
                )
                continue
            if lines is None:
                report["missing_source_file"].append(
                    {"node": node.label, "reference": raw, "file": file_name}
                )
                continue

            if span is None or span[0] < 1 or span[1] > len(lines):
                report["line_out_of_range"].append(
                    {"node": node.label, "reference": raw, "line": reading.line,
                     "file_lines": len(lines)}
                )
                continue
            lo, hi = span

            if not eq:
                entry = {"node": node.label, "reference": raw}
                report["unverified_no_eqlabel"].append(entry)
                # The cited lines are already read for the bounds check above, so
                # the scaffolding look costs one regex and no I/O. The reference
                # stays a line-only one either way — this is an extra flag on it,
                # not a different category.
                if _is_scaffolding_span(lines, lo, hi):
                    report["line_only_on_scaffolding"].append(entry)
                continue

            # eqLabel check: does the label token appear within ``window`` lines of
            # the cited span? Format-agnostic — matches \label{eq}, \eqn\eq, \ref{eq},
            # or a bare \eq. Boundary-guarded so a label is not matched inside a
            # longer token (`\QS` inside `\QSQS`); see _label_token.
            token = _label_token(eq)
            start = max(0, lo - 1 - window)
            end = min(len(lines), hi + window)
            if any(token.search(line) for line in lines[start:end]):
                continue
            # Not near the cited line. Split the two failures: a label present
            # elsewhere in the file is DRIFT (wrong line anchor); a label absent
            # from the whole file is a different defect (label_not_in_source) — e.g.
            # a printed equation number that never appears as a source token.
            if any(token.search(line) for line in lines):
                report["drift"].append(
                    {"node": node.label, "reference": raw, "eq_label": eq,
                     "line": reading.line, "window": window}
                )
            else:
                report["label_not_in_source"].append(
                    {"node": node.label, "reference": raw, "eq_label": eq,
                     "line": reading.line}
                )

    issue_total = sum(
        len(report[key])
        for key in ("drift", "label_not_in_source", "unresolved_paper",
                    "missing_source_file", "inaccessible_paths", "line_out_of_range", "malformed")
    )
    report["ok"] = issue_total == 0
    report["summary"] = (
        f"Checked {report['checked']} reference(s): {issue_total} issue(s), "
        f"{len(report['drift'])} drift, "
        f"{len(report['label_not_in_source'])} label-not-in-source, "
        f"{len(report['unverified_no_eqlabel'])} line-only (no eqLabel)."
    )
    return report
