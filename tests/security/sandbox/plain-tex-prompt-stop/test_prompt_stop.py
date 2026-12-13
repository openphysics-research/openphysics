r"""A TeX child that asks a question stops; it never reads the daemon's stdin.

harvmac asks the terminal `big or little (b/l)?` before it will typeset
anything. OpenPhysics answers that one question ahead of the compile. What
matters for safety is the case it does *not* answer: a source asking something
else must stop deterministically, and it must stop because there is no terminal
to read — not because a prompt happened to be matched.

The probe and `compile_latex` both run inside a stdio MCP server whose stdin is
the live JSON-RPC pipe. A TeX child that inherited it would read the protocol
stream as an answer. Closing stdin is what makes an unmatched prompt a stop
rather than a hang or a protocol corruption, and this exercises it against a
real engine.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from openphysics.capabilities.literature.plain_tex_probe import (
    ProbeFailed,
    log_shows_interactive_stop,
    probe_equation_sites,
    wrapper_body,
)


pdftex = shutil.which("pdftex")
requires_pdftex = pytest.mark.skipif(pdftex is None, reason="no local pdftex")

_HARVMAC = shutil.which("kpsewhich") and subprocess.run(
    ["kpsewhich", "harvmac.tex"], capture_output=True, text=True, check=False
).stdout.strip()
requires_harvmac = pytest.mark.skipif(
    not _HARVMAC, reason="no harvmac.tex in the local TeX install"
)


def _doctored_harvmac(target: Path) -> None:
    r"""A harvmac whose prompt is spelled differently from the wrapper's rebind.

    `harvmac.tex:51` reads `\read-1 to\answ`. Respacing it to `\read -1 to \answ`
    is still valid TeX and still asks the same question — but it no longer
    matches the wrapper's delimiters, which is exactly the case the wrapper
    cannot answer.
    """
    text = Path(_HARVMAC).read_text(encoding="utf-8", errors="replace")
    assert r"\read-1 to\answ" in text, "harvmac's prompt is not where expected"
    target.write_text(
        text.replace(r"\read-1 to\answ", r"\read -1 to \answ"),
        encoding="utf-8",
    )


@requires_pdftex
@requires_harvmac
def test_a_prompt_the_wrapper_cannot_answer_stops_deterministically(
    tmp_path: Path,
) -> None:
    """Not a hang, not a wrong answer read off some other stream: a stop, with
    a diagnostic that names the cause."""
    source = tmp_path / "source"
    source.mkdir()
    _doctored_harvmac(source / "harvmacX.tex")
    (source / "main.tex").write_text(
        "\\input harvmacX\n\\eqn\\aaa{ a = b }\n\\bye\n", encoding="utf-8"
    )
    with pytest.raises(ProbeFailed) as excinfo:
        probe_equation_sites(source, "main.tex", pdftex)
    assert excinfo.value.interactive, "an unanswered prompt must be reported as one"
    assert "interactive prompt" in str(excinfo.value)


@requires_pdftex
@requires_harvmac
def test_the_ordinary_harvmac_prompt_is_answered_and_the_paper_indexes(
    tmp_path: Path,
) -> None:
    """The other side of the same mechanism: the prompt OpenPhysics does answer
    never reaches the terminal at all, and the compile runs clean."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\input harvmac\n"
        "\\newsec{One}\n"
        "\\eqn\\aaa{ a = b }\n"
        "\\eqn\\bbb{ c = d }\n"
        "\\bye\n",
        encoding="utf-8",
    )
    sites = probe_equation_sites(source, "main.tex", pdftex)
    assert [site.number for site in sites] == ["1.1", "1.2"]


@requires_pdftex
@requires_harvmac
def test_the_child_stops_even_when_an_answer_is_piped_at_it(tmp_path: Path) -> None:
    r"""Why the wrapper exists at all: under `-interaction=nonstopmode` TeX
    refuses *every* terminal read, so feeding it `b` on stdin does not help. A
    design that piped an answer instead of rebinding `\read` would fail here —
    and would have left the daemon's stdin attached to do it."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\input harvmac\n\\eqn\\aaa{ a = b }\n\\bye\n", encoding="utf-8"
    )
    # No wrapper: the raw paper, with an answer piped in.
    proc = subprocess.run(
        [
            pdftex,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-draftmode",
            "-jobname=main",
            r"\input{main.tex}",
        ],
        cwd=source,
        input=b"b\n",
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode != 0
    log = (source / "main.log").read_text(encoding="utf-8", errors="replace")
    assert log_shows_interactive_stop(log)


@requires_pdftex
def test_the_wrapper_is_only_installed_for_a_harvmac_source(tmp_path: Path) -> None:
    r"""A paper that does not load harvmac keeps its own `\read`. The rebind is
    an answer to one package's question, not a policy about the primitive."""
    assert r"\def\read-1 to\answ" not in wrapper_body(harvmac=False)
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\magnification=1200\n$$ a = b \\eqno(1) $$\n\\bye\n", encoding="utf-8"
    )
    sites = probe_equation_sites(source, "main.tex", pdftex)
    assert [site.number for site in sites] == ["1"]
