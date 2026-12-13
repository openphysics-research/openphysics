# Paper fixtures

Tier-2 literature samples for equation indexing. Every source here is
project-authored and freely redistributable; no arXiv-sourced paper is
committed. Each directory is a `literature/<folder>/` projection in miniature —
a `source/` tree and the `paper.pdf` the index is verified against.

The PDFs are built once, at authoring time, from the sources beside them; tests
read them and never build. They are Ghostscript-shrunk copies of the direct TeX
output, which changes nothing the extractor reads.

| Fixture | Format | What it pins |
| --- | --- | --- |
| `plain-literal/` | plain TeX | Literal `\eqno` tags, section-prefixed, no macro package. A commented-out display is not a site. Scan verifies. |
| `plain-leqno/` | plain TeX | `\leqno` puts the tag at the left margin, recognized by the standalone-box rule rather than the right-margin one, mixed with `\eqno`. Scan verifies. |
| `harvmac-basic/` | harvmac | The full vocabulary across an `\input` tree with a sub-file in its own directory: `\eqn`, `\eqnn` allocated several lines above the display that places it, `\eqna` with lettered sub-equations, `\newsec`, `\appendix`, and a literal `\eqno` interleaved. Scan verifies with exact per-file attribution. |
| `harvmac-unsupported-twocol/` | plain TeX | A two-column layout whose columns hold too few lines to separate, so the page folds to y-ordering — and whose columns' equations interleave vertically, so that fold recovers `(1),(3),(2),(4)`. The scan's prediction is right and the extraction is not, so the gate refuses. |
| `twocol-banded/` | plain TeX | The other side of the band threshold: columns each well above `_MIN_BAND_LINES` lines and set far enough apart to merge into two intervals, so the real separation path runs and the page is read column-wise. Its equations interleave vertically, so a y-fold would have refused; band separation is what lets it verify. |
| `twocol-folded-verifies/` | plain TeX | A folded two-column page that verifies: below the band threshold, but with both left-column displays above both right-column ones, so descending y and column order coincide. Pins that the fold is wrong only under interleaving, and that the map it caches is correct. |
| `plain-probe-verified/` | plain TeX | A numbering scheme of the paper's own: a `\display` wrapper that bakes each tag with `\xdef` and hands it to `\eqno`, under a part-lettered counter. No printed tag is spelled anywhere in the source, so the scan predicts nothing and refuses — and the compile probe reads all five numbers off TeX itself. The fixture that pins the plain-TeX probe tier. |
| `plain-input-escape/` | plain TeX | `\input` targets pointing outside the source tree. Only the one target inside it is read; the escaping ones are skipped, never opened. No PDF: the confinement is a scanner property. |
| `latex-jheppub-compile/` | LaTeX | A paper needing `jheppub.sty` and nothing else unusual — the single most common reason a hep-th paper fails to compile on an ordinary install. Pins that the vendored TeX tree makes it compile, and that a user's own copy still wins. No PDF: this fixture is compiled, not indexed. |
| `latex-scan-verified/` | LaTeX | The standard amsmath idiom the scan reads: `equation`, `align` with `\nonumber`, a starred environment, `multline`, a hand-written `\tag` that prints verbatim without advancing the counter, and a `\label` written *between* two `align` rows — which binds to the following row, as LaTeX's own aux file records. Scan verifies. |
| `latex-alias-verified/` | LaTeX | Every display opened and closed through the author's own `\be`/`\ee`/`\bea` macros, plus a starred alias and definitions whose bodies carry more than a delimiter and so register nothing. Scan verifies. |
| `latex-scan-refused/` | LaTeX | A custom `\eqn{body}[label]` display wrapper, statically invisible to the scan. The gate refuses and the LaTeX compile probe serves the paper; this is the fixture that keeps the probe path pinned. |

Rebuilding a PDF: run the engine in the fixture's own `source/` directory
(`pdftex` for the plain-TeX fixtures, `pdflatex` twice for the LaTeX ones), then
move the output up to `paper.pdf`. `harvmac-basic/` additionally needs a
build-time wrapper that rebinds harvmac's interactive page-size `\read`, which
is not part of the shipped code:

```tex
\let\OPread\read \def\read-1 to\answ{\global\def\answ{b }}
\input main.tex
```

compiled as `pdftex -interaction=nonstopmode -jobname=main "\input <wrapper>"`
with stdin closed.
