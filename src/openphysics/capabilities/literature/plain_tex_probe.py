r"""The plain-TeX compile probe: the tier a plain-TeX paper takes when the scan
does not verify.

The scanner reads a paper's numbering vocabulary statically and is right about
most plain-TeX papers, but it can only recognize idioms it was taught. A paper
whose displays come out of a macro the scanner has never seen simply has no
prediction, and the gate refuses. This probe answers the same question by
running the paper: the numbers TeX itself prints are read off the engine, not
inferred from the source.

Why two hooks, and why the scanner cannot be replaced by this. `\eqno` and
`\leqno` are engine *primitives* placed by TeX's display-math builder;
`\eqalignno`/`\leqalignno` are plain.tex *macros* over `\halign` whose tags are
ordinary right-column material that never touches `\eqno`. Plain TeX has no
counter layer, so there is no single lower-level definition to hook. A paper
that pastes its own `\halign`-based display macro bypasses the second hook
silently — and the gate then catches it as a missing-tag mismatch. The probe
also cannot run at all without pdftex and the paper's macro packages, which is
exactly the hole the scanner covers.

Nothing this probe produces is trusted on its own either: its sequence goes
through the same PDF verification gate the scan does, and a disagreement is a
refusal, never a cached map.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .plain_tex import EqSite


# Bumped when the wrapper below changes in a way that could alter what it
# captures. Recorded in the cache metadata; a bump invalidates every map an
# older probe built.
PROBE_VERSION = 1

PROBE_FILENAME = "openphysics-plain-probe.tex"

#: Ceiling on one probe compile. A paper build is already seconds against a
#: network fetch; a source that loops is not going to finish.
PROBE_TIMEOUT = 180


# The wrapper is `\input` ahead of the paper, which is then compiled verbatim —
# no source file is rewritten, so `\inputlineno` is the true original-source
# line throughout.
#
# `\space` after each field is load-bearing: both the delimited-argument scan
# and `\the\inputlineno` swallow the space token that follows them, so a
# wrapper written without it logs `NUM=(1.1)  LINE=3FILE=main`.
_PROBE_HEAD = r"""% --- OpenPhysics plain-TeX equation-number probe (auto-generated; do not edit) ---
\catcode`\@=11
\newwrite\op@eqlog
\immediate\openout\op@eqlog=\jobname.eqmap
\def\op@currfile{\jobname}
\def\op@log#1{\immediate\write\op@eqlog{NUM=#1\space LINE=\the\inputlineno\space FILE=\op@currfile}}
\def\op@rowtag#1{\op@log{#1}#1}
"""

# Hook 1: the display-number primitives. The delimited `#1$$` argument captures
# the tag tokens, which `\write` then expands — so a tag assembled by any macro
# scheme, harvmac's `\eqn` included, logs the form it prints.
_PROBE_EQNO = r"""\let\op@eqno\eqno
\let\op@leqno\leqno
\def\eqno#1$${\op@log{#1}\op@eqno#1$$}
\def\leqno#1$${\op@log{#1}\op@leqno#1$$}
"""

# Hook 2: plain.tex's `\eqalignno`/`\leqalignno`, copied VERBATIM from
# plain.tex:1129-1138 with only the tag column instrumented. `\@lign`, `\displ@y`
# and the tabskip bookkeeping the bodies reference are invoked, never redefined.
#
# The tag is captured once, by `\op@rowtag`, and logged and typeset from that one
# copy: TeX allows only a single `##` per `\halign` template column, so the
# natural-looking `\op@log{##}##` is rejected outright with
# `! Only one # is allowed per tab.`
_PROBE_EQALIGNNO = r"""\def\eqalignno#1{\displ@y \tabskip\centering
  \halign to\displaywidth{\hfil$\@lign\displaystyle{##}$\tabskip\z@skip
    &$\@lign\displaystyle{{}##}$\hfil\tabskip\centering
    &\llap{$\@lign\op@rowtag{##}$}\tabskip\z@skip\crcr
    #1\crcr}}
\def\leqalignno#1{\displ@y \tabskip\centering
  \halign to\displaywidth{\hfil$\@lign\displaystyle{##}$\tabskip\z@skip
    &$\@lign\displaystyle{{}##}$\hfil\tabskip\centering
    &\kern-\displaywidth\rlap{$\@lign\op@rowtag{##}$}\tabskip\displaywidth\crcr
    #1\crcr}}
"""

# harvmac asks the terminal `big or little (b/l)?` through `\read-1 to\answ`
# (harvmac.tex:51). Under `-interaction=nonstopmode` a terminal read is an
# emergency stop even with input piped in — nonstopmode forbids terminal reads
# outright — so the prompt has to be answered before it is asked. This rebinds
# `\read` with the exact delimiters harvmac uses and answers `b`.
#
# The rebind is permanent for the job, with no self-restore: a self-restoring
# body never runs when the delimiters do not match, so it adds fragility rather
# than safety. A paper using `\read` for something else either matches these
# delimiters (a harmless no-op) or errors — and a probe that errors leaves the
# scan's earlier refusal standing as the verdict, which is the honest answer.
_PROBE_READ = r"""\let\op@read\read
\def\read-1 to\answ{\global\def\answ{b }}
"""

_PROBE_TAIL = r"""\catcode`\@=12
% --- end OpenPhysics probe ---
"""

_HARVMAC_RE = re.compile(r"\\input\s+harvmac\b|\\input\s*\{\s*harvmac\s*\}")

_EQMAP_LINE_RE = re.compile(
    r"^NUM=(?P<num>.*?)\s+LINE=(?P<line>\d+)\s+FILE=(?P<file>\S*)\s*$", re.MULTILINE
)

# Tag normalization. What the hooks capture is raw token expansion, not a
# printed string: harvmac's `\eqna` tags arrive as `\hbox {$(1.1a)$}` and its
# appendix tags as `(\hbox {A.}1)`. Stripping control sequences, braces, dollars
# and whitespace leaves the printed characters, and the parenthesized group is
# the tag.
_CONTROL_SEQ_RE = re.compile(r"\\[A-Za-z@]+\s?|\\.")
_PAREN_RE = re.compile(r"\(([^()]*)\)")

# The two ways a TeX child stops at an interactive prompt. The first is TeX's
# own report of a terminal read under nonstopmode; the second is what a harvmac
# variant whose `\read` spelling differs from the wrapper's produces.
_INTERACTIVE_LOG_RE = re.compile(
    r"<read \*>|Use of \\read doesn't match its definition"
)


def wrapper_body(*, harvmac: bool) -> str:
    """The probe wrapper for one paper.

    The `\\read` rebind is included only for a source that loads harvmac, since
    it is a targeted answer to that package's page-size prompt rather than a
    general policy about `\\read`.
    """
    parts = [_PROBE_HEAD, _PROBE_EQNO, _PROBE_EQALIGNNO]
    if harvmac:
        parts.append(_PROBE_READ)
    parts.append(_PROBE_TAIL)
    return "".join(parts)


def source_loads_harvmac(text: str) -> bool:
    return _HARVMAC_RE.search(text) is not None


def log_shows_interactive_stop(log_text: str) -> bool:
    r"""Whether a TeX log records a stop at an interactive prompt.

    Two signatures, both reproduced on the dev host: `<read *>` beside an
    emergency stop, which is TeX's own report of a terminal read it cannot
    perform, and `Use of \read doesn't match its definition`, which is what a
    harvmac variant spelling its prompt differently produces against the
    wrapper's rebind.
    """
    return _INTERACTIVE_LOG_RE.search(log_text) is not None


def normalize_tag(raw: str) -> str | None:
    """The printed tag inside one raw captured expansion, or ``None``.

    ``None`` covers the rows that print no number at all: an `\\eqalignno` row
    with an empty tag column logs `NUM=` with nothing after it, and such a row
    is not a numbered equation.
    """
    text = _CONTROL_SEQ_RE.sub("", raw)
    text = re.sub(r"[{}$]", "", text)
    text = re.sub(r"\s+", "", text)
    match = _PAREN_RE.search(text)
    if match is None:
        return None
    return match.group(1) or None


class ProbeUnavailable(Exception):
    """No plain-TeX engine could be resolved, so the probe tier cannot run."""


class ProbeFailed(Exception):
    """The probe ran but produced nothing usable.

    ``interactive`` marks the deterministic-EOF case: the compile stopped at a
    prompt it could not answer, which is a different remedy from a source error.
    """

    def __init__(self, message: str, *, interactive: bool = False) -> None:
        super().__init__(message)
        self.interactive = interactive


def probe_equation_sites(
    source_dir: Path, main_tex: str, engine: str
) -> list[EqSite]:
    """Compile the paper under the probe and read off its printed numbers.

    Returns the sites in printing order. Every row of a multi-row
    `\\eqalignno` block reports the display's *closing* line —
    `\\inputlineno` at `\\halign` expansion time — which is the same
    approximation the LaTeX/amsmath probe carries; a range `file_line` absorbs
    it. Single `\\eqno` displays are exact.

    File attribution degrades to the jobname for every record. Plain TeX has no
    file-name primitive and no `currfile` equivalent, and a wrapper around
    `\\input` was measured to break otherwise-clean compiles rather than
    degrade: the bare `\\input name` form every real plain-TeX paper writes
    cannot be intercepted without a delimiter scan that runs away inside the
    paper's own macros. Lines stay true throughout — `\\inputlineno` reports the
    original line of whichever file TeX is reading — so an equation inside an
    `\\input` sub-file is recorded under the *main* file's name at the
    sub-file's own line, and is addressed that way: `main.tex:<line>` finds it
    through the `_lookup` stem tier, `sub.tex:<line>` does not.
    """
    from .latex import _read_main_tex

    text = _read_main_tex(source_dir, main_tex, error_type=ProbeFailed)

    with tempfile.TemporaryDirectory(prefix="openphysics-plaineq-") as tmp:
        work = Path(tmp)
        shutil.copytree(source_dir, work, dirs_exist_ok=True)
        (work / PROBE_FILENAME).write_text(
            wrapper_body(harvmac=source_loads_harvmac(text)), encoding="utf-8"
        )
        jobname = Path(main_tex).stem
        probe_stem = Path(PROBE_FILENAME).stem
        # `-no-shell-escape` refuses `\write18` shell-out from the paper's own
        # source; the probe does not use shell-escape. `-draftmode` skips the
        # PDF write, which the probe never reads.
        cmd = [
            engine,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error=0",
            "-draftmode",
            f"-jobname={jobname}",
            rf"\input{{{probe_stem}}}\input{{{main_tex}}}",
        ]
        from ..child_env import child_environment
        from ..tex_inputs import apply_texinputs

        env = apply_texinputs(child_environment(), (work / main_tex).parent)
        try:
            # Runs inside a stdio MCP server: the child must see EOF, never the
            # server's JSON-RPC input pipe. A prompt the wrapper did not answer
            # is then a deterministic stop rather than a hang.
            proc = subprocess.run(
                cmd,
                cwd=work,
                check=False,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=PROBE_TIMEOUT,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProbeFailed(
                f"The plain-TeX probe timed out (>{PROBE_TIMEOUT}s) on {main_tex!r}."
            ) from exc

        sites = _read_eqmap(work / f"{jobname}.eqmap")
        log_path = work / f"{jobname}.log"
        log_tail = ""
        if os.path.isfile(log_path):
            # Read inside the temp dir's scope; the whole work tree goes away
            # when this block exits.
            log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]

    if sites:
        return sites
    if log_shows_interactive_stop(log_tail):
        raise ProbeFailed(
            f"TeX stopped at an interactive prompt while compiling {main_tex!r} and "
            "no equation numbers were captured. OpenPhysics answers harvmac's own "
            "page-size prompt, but this source asks something else, and a TeX child "
            "never has a terminal to answer from.",
            interactive=True,
        )
    raise ProbeFailed(
        f"The plain-TeX probe compiled {main_tex!r} but captured no equation "
        f"numbers (engine exit {proc.returncode})."
    )


def _read_eqmap(path: Path) -> list[EqSite]:
    if not os.path.isfile(path):
        return []
    sites: list[EqSite] = []
    for match in _EQMAP_LINE_RE.finditer(
        path.read_text(encoding="utf-8", errors="replace")
    ):
        tag = normalize_tag(match.group("num"))
        if tag is None:
            continue
        sites.append(
            EqSite(
                number=tag,
                file=match.group("file"),
                line=int(match.group("line")),
                label=None,
            )
        )
    return sites
