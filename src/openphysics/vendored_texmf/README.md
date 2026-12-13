# vendored_texmf

A small, additive TeX search tree that ships with OpenPhysics and is appended
to `TEXINPUTS` for every TeX child the backend spawns. Its purpose is narrow:
papers fetched from arXiv compile against a full TeX Live, and a user's local
install often is not one. A file here lets such a paper compile and index
where it would otherwise fail on a missing package.

It is appended, never prepended. A user's own copy of any file here — from
TeX Live, from `TEXMFHOME` — wins; the vendored copy is the last resort.

## Relationship to the OpenPhysics license

OpenPhysics is Apache-2.0. No file in this tree is: each ships under the
license its own header declares, listed below. Each is an unmodified
third-party work. Nothing here is relicensed, and the Apache-2.0 grant does
not extend to these files.

No OpenPhysics source imports, links against, includes, or derives from any
file here. They are read by TeX compilers spawned by OpenPhysics.

## Ship set

Every file is redistributed **unmodified**, under a license verified from its
own header against the publisher's official distribution, with that license
notice intact.

| File | Source | License | sha256 | Fetched |
| --- | --- | --- | --- | --- |
| `tex/latex/jheppub.sty` | SISSA Medialab, JHEP author area | LPPL 1.3 or later (in-file header; Copyright 2013 SISSA Medialab) | `478c47bf3d831b723766104b4c506de19f04bf5ede537cc25aeda9f3f5ade2a0` | 2026-08-19 |
| `tex/latex/JHEP3.cls` | SISSA official JHEP class archive (CLASSVRS) | "Copyright JHEP 2002: it can be freely distributed but NOT modified preserving its name, even in similar forms" | `76d99e755440b4de06bfd8f0d6bded8aecd7753c751fdac1db817d44ed3fbb07` | 2026-08-21 |
| `tex/latex/JHEP.cls` | SISSA official JHEP class archive (CLASSVRS), v2.0.2 | "Copyright JHEP 1998 under GPL: it can be freely distributed but NOT modified preserving its name, even in similar forms" | `cb951126f22bfe559a1082d9f6a288116d5b3eff4763aeec61f25af4324e3c57` | 2026-08-21 |
| `tex/latex/iopart.cls` | IOP Publishing, *IOP LaTeX Guidelines* package (2017) | LPPL (in-file header; Current Maintainer: IOP Publishing Ltd) | `edb9f218ca28a242c794d2c798dccc9dd1e5db12b7b872cdb1fad4e835d7636f` | 2026-08-21 |
| `tex/latex/iopart10.clo` | same IOP package as `iopart.cls` | ships under `iopart.cls`'s LPPL grant, same package and maintainer | `bc0939676884772127f052a5fb995798bb36877305c3fa29b69752f477993b80` | 2026-08-21 |
| `tex/latex/iopart12.clo` | same IOP package as `iopart.cls` | ships under `iopart.cls`'s LPPL grant, same package and maintainer | `3294e68650785bc3c87b882d9e407638eaee016fb608f5c68dc79ff00c97e0cb` | 2026-08-21 |
| `tex/latex/lgrenc.def` | CTAN, `greek-fontenc` | LPPL 1.3 or later (in-file header; © 2010–2023 Günter Milde) | `eea205ea8d432905b35cc80d3f307d61e9d9aeec78adc8bb306c414385675fd1` | 2026-08-21 |
| `tex/latex/greek-fontenc.def` | CTAN, `greek-fontenc` (owner-supplied copy) | LPPL 1.3 or later (in-file header; © 2013–2023 Günter Milde) | `8e466802a4a1ceecfbfaef4c1991d0ea70954e3cded3a3059e3a70a3ab736abf` | 2026-09-04 |
| `lppl.txt` | <https://www.latex-project.org/lppl.txt> | LPPL 1.3c, verbatim | `f0f307427080e67974f58f6b7f732039a966b3a7ae480dedee3275907104ac1f` | 2026-08-20 |
| `gpl-2.0.txt` | SPDX license list, GPL-2.0-only | GNU GPL v2, verbatim | `aaf135472f81c5b4a0dca9367e5bb5e9750032b5bebe5442b36e4c0a47430df3` | 2026-08-21 |

A class file is only useful with whatever it loads. `iopart.cls` `\input`s
`iopart1<size>.clo` unconditionally, so the two size options ship with it and
an `iopart` document compiles from this tree alone.

`lgrenc.def` `\input`s `greek-fontenc.def`, so the two ship together: with
only the first, a host holding neither still failed — on the companion's name
rather than the encoding's.

`greek-fontenc.def` came from a copy the project owner supplied, and its LPPL
grant is verified from that copy's own header. The independent cross-check
against CTAN's distribution could not be completed at vendoring time, so this
row rests on the in-file grant plus that provenance, which is what its Source
column records.

`JHEP.cls`'s 1998 grant names "GPL" without a version. GPL v2 is the version
current at that date and is the text shipped here as `gpl-2.0.txt`; the grant
itself is the file's own header line, which travels with the file.

Two files named `JHEP.cls` circulate. The one here is SISSA's v2.0.2 carrying
the 1998 JHEP copyright; a differently-licensed 1997 SISSA file of the same
name is in wide mirror circulation and is not what ships.

`feynmp.sty` is **not** vendored. The circulating file is docstrip output with
its comments stripped, and its own header refuses the redistribution this tree
would perform: "Therefore you can NOT redistribute and/or modify THIS file."
The GPL grant it carries covers the complete `feynmf.dtx` + `feynmf.ins`
source, not this generated file.

## Adding a file

A data change with a license check, not a code change: drop it under `tex/`,
verify its license from the publisher's own distribution, and record the row
above with its sha256. A test fails if a file ships without a row here.
