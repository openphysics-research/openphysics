# OpenPhysics scaffold templates

These trees are declared package data, so they ship in the wheel at
`openphysics/templates/` exactly as they sit here, and are copied into a
project by the `cap.latex.*` tools. Nothing here is seeded into a project at
init — there is one master copy in the install, and the tools copy from it on
demand.

## `paper-skeleton/`

The master paper directory `new_latex_document` copies: `main.tex` (OpenPhysics
house style) plus empty `sections/` and `img/` directories (the Writer/Editor
`\input` section files under `sections/`). The `\bibliography` line in `main.tex`
carries the `<OPENPHYSICS_BIB>` token, rewired at copy time to the project's
consolidated `literature/references.bib`.

The empty `sections/` and `img/` dirs are held in git — and in the wheel — by
`.gitkeep` markers; `new_latex_document` strips the markers when it copies. The
wheel inclusion of those dotfiles depends on the `templates/**/.*` package-data
pattern in `pyproject.toml` (guarded by a release gate in `tools/build.sh`).

### Per-project override

`new_latex_document` copies from this bundled master **unless** a project
supplies its own skeleton at `.openphysics/templates/paper-skeleton/` containing
a `main.tex`. Drop an edited copy there to give one project a custom house style
without touching the install. The daemon never writes to that path — it is a
pure, optional override the user creates by hand. A document made without a
name takes each top-level entry of the skeleton whole where its folder holds no
entry of that name, and keeps the folder's own where it does; a document's name
cannot be that of a top-level entry, with or without `.tex`.

## `bst/`

Bundled BibTeX styles, prepended to `BSTINPUTS` by `compile_latex` so bibtex
resolves them without relying on the host TeX install. Not copied into projects.
See `bst/README.md`.
