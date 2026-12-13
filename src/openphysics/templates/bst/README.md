# Bundled BibTeX styles

`.bst` files here are prepended to `BSTINPUTS` by `compile_latex`, so bibtex
resolves them without relying on the host TeX install. They are **not** copied
into projects.

## utphys.bst

UT-Physics BibTeX style, ver. 3.1, by Jacques Distler (UT Austin). Derived from
the freely-distributable `ieeetr` style (Howard Trickey, Oren Patashnik). Adds
hep-oriented abbreviations plus `eprint`/`archive`/`doi`/`collaboration` fields.

- Source: https://golem.ph.utexas.edu/~distler/TeXstuff/utphys.bst (canonical
  upstream; the CTAN-indexed copy under `findbib/` is a stale v1.2).
- Referenced by the paper skeleton's `\bibliographystyle{utphys}`.
