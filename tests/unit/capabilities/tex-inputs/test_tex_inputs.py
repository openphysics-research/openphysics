r"""The ``TEXINPUTS`` construction shared by every TeX child.

The element order here is normative, not stylistic: it decides whether a
user's own copy of a package or OpenPhysics's shipped copy is the one a paper
compiles against. Both directions were verified by compiling on the dev host —
with the default-expansion marker ahead of the vendored entry a `~/texmf` copy
wins; with the vendored entry written first it shadows the user's copy.
"""

from __future__ import annotations

import os
from pathlib import Path

from openphysics.capabilities.tex_inputs import (
    apply_texinputs,
    texinputs_value,
    vendored_texmf_root,
)


def _elements(value: str) -> list[str]:
    return value.split(os.pathsep)


def test_the_main_directory_leads() -> None:
    """A paper's own files, and the siblings it `\\input`s by bare name, resolve
    ahead of anything installed."""
    assert _elements(texinputs_value("/work/paper"))[0] == "/work/paper"


def test_the_default_expansion_marker_precedes_the_vendored_entry() -> None:
    """The normative order. kpathsea expands the empty element into the user's
    whole default tree; ahead of the vendored entry that tree wins, behind it
    the vendored copy shadows a file the user already installed."""
    elements = _elements(texinputs_value("/work/paper"))
    vendored = [index for index, part in enumerate(elements) if "vendored_texmf" in part]
    assert vendored, f"no vendored element in {elements}"
    marker = elements.index("")
    assert marker < vendored[0], (
        f"the default-expansion marker must precede the vendored entry: {elements}"
    )


def test_the_vendored_entry_searches_recursively() -> None:
    """`//` is kpathsea's recursive suffix, so the tree can be organized by
    TeX's own conventions rather than flattened."""
    vendored = [part for part in _elements(texinputs_value("/work")) if "vendored_texmf" in part]
    assert vendored and vendored[0].endswith("//")


def test_an_ambient_texinputs_is_preserved() -> None:
    """A user who set TEXINPUTS meant it; it keeps its place ahead of ours."""
    elements = _elements(texinputs_value("/work", "/user/styles"))
    assert elements[1] == "/user/styles"
    assert "vendored_texmf" in elements[-1]


def test_apply_texinputs_folds_the_env_s_own_value_in() -> None:
    env = {"TEXINPUTS": "/user/styles", "PATH": "/usr/bin"}
    apply_texinputs(env, "/work")
    assert "/user/styles" in env["TEXINPUTS"]
    assert env["TEXINPUTS"].startswith("/work" + os.pathsep)
    assert env["PATH"] == "/usr/bin"


#: Each shipped file, and a phrase from the license grant its own header
#: carries. Presence alone would pass on a file swapped for a differently
#: licensed one of the same name, so the grant is asserted with it.
_SHIP_SET = {
    "jheppub.sty": "LaTeX Project Public License",
    "iopart.cls": "Licensed under the LPPL",
    "JHEP3.cls": "Copyright JHEP 2002",
    "JHEP.cls": "Copyright JHEP 1998 under GPL",
    "lgrenc.def": "LaTeX Project Public License",
    "greek-fontenc.def": "LaTeX Project Public License",
}


def test_the_vendored_tree_ships_the_whole_set() -> None:
    """The publisher classes and the encoding definition no distribution
    carries and no author bundles — `jheppub.sty` alone blocked 13 of 34 papers
    in the field report this tree answers."""
    root = vendored_texmf_root()
    for name, grant in _SHIP_SET.items():
        found = root / "tex" / "latex" / name
        assert found.is_file(), f"{name} does not ship"
        assert grant in found.read_text(encoding="utf-8", errors="replace"), (
            f"{name} ships without the license grant its row in the README claims"
        )


def test_a_shipped_class_brings_what_it_unconditionally_loads() -> None:
    """A class file alone is not a working class. `iopart.cls` `\\input`s a size
    option on every run, so shipping it without those files would resolve the
    class and then fail on its first line — verified by compiling on the dev
    host, which is how the gap was found."""
    root = vendored_texmf_root()
    iopart = (root / "tex" / "latex" / "iopart.cls").read_text(encoding="utf-8")
    assert "\\input{iopart1\\@ptsize.clo}" in iopart
    for size in ("10", "12"):
        assert (root / "tex" / "latex" / f"iopart{size}.clo").is_file()
    # The same shape one file down: `lgrenc.def` `\input`s `greek-fontenc.def`
    # unconditionally, so a host with neither used to fail on the companion's
    # name instead of the encoding's. Both halves now ship.
    lgrenc = (root / "tex" / "latex" / "lgrenc.def").read_text(encoding="utf-8")
    assert r"\input{greek-fontenc.def}" in lgrenc
    assert (root / "tex" / "latex" / "greek-fontenc.def").is_file()


def test_the_referenced_license_texts_ship_beside_the_files() -> None:
    """Two grants are named across the ship set, so both texts travel with it."""
    root = vendored_texmf_root()
    lppl = (root / "lppl.txt").read_text(encoding="utf-8")
    assert "LaTeX Project Public License" in lppl and "1.3c" in lppl
    gpl = (root / "gpl-2.0.txt").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in gpl and "Version 2, June 1991" in gpl


def test_the_ship_set_is_only_what_the_readme_records() -> None:
    """Adding a file here is a license decision. A file that appears in the
    tree without a row in the README has not had one made for it."""
    root = vendored_texmf_root()
    readme = (root / "README.md").read_text(encoding="utf-8")
    shipped = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.name != "README.md"
    )
    for name in shipped:
        assert name in readme, f"{name} ships but the README records no license for it"


def test_the_tree_is_package_data_beside_the_other_authored_trees() -> None:
    root = vendored_texmf_root()
    assert root.is_dir()
    assert root.parent.name == "openphysics"
    assert (root.parent / "skill-source").is_dir()


#: The sha256 of each file as fetched from its publisher, recorded in the
#: tree's README alongside the source it came from. Every grant in this ship
#: set permits redistribution only *unmodified* — two of them by name — so the
#: obligation is a byte-level one and is checked as one.
_RELEASE_DIGESTS = {
    "tex/latex/jheppub.sty": "478c47bf3d831b723766104b4c506de19f04bf5ede537cc25aeda9f3f5ade2a0",
    "tex/latex/JHEP3.cls": "76d99e755440b4de06bfd8f0d6bded8aecd7753c751fdac1db817d44ed3fbb07",
    "tex/latex/JHEP.cls": "cb951126f22bfe559a1082d9f6a288116d5b3eff4763aeec61f25af4324e3c57",
    "tex/latex/iopart.cls": "edb9f218ca28a242c794d2c798dccc9dd1e5db12b7b872cdb1fad4e835d7636f",
    "tex/latex/iopart10.clo": "bc0939676884772127f052a5fb995798bb36877305c3fa29b69752f477993b80",
    "tex/latex/iopart12.clo": "3294e68650785bc3c87b882d9e407638eaee016fb608f5c68dc79ff00c97e0cb",
    "tex/latex/lgrenc.def": "eea205ea8d432905b35cc80d3f307d61e9d9aeec78adc8bb306c414385675fd1",
    "tex/latex/greek-fontenc.def": "8e466802a4a1ceecfbfaef4c1991d0ea70954e3cded3a3059e3a70a3ab736abf",
    "lppl.txt": "f0f307427080e67974f58f6b7f732039a966b3a7ae480dedee3275907104ac1f",
    "gpl-2.0.txt": "aaf135472f81c5b4a0dca9367e5bb5e9750032b5bebe5442b36e4c0a47430df3",
}


def test_every_vendored_copy_is_byte_identical_to_its_recorded_release() -> None:
    """An edit to a file here — even a well-meant one — breaks the grant it
    ships under. The digests are the ones recorded in the README against the
    source each file was fetched from."""
    import hashlib

    root = vendored_texmf_root()
    for relative, expected in _RELEASE_DIGESTS.items():
        path = root / relative
        assert path.is_file(), f"{relative} is recorded but does not ship"
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual == expected, (
            f"{relative} differs from the release it was vendored from "
            f"(recorded {expected}, found {actual})"
        )


def test_the_readme_records_the_digest_of_every_file_it_ships() -> None:
    """The README's sha256 column is the record the check above is written
    against, so the two cannot drift apart silently."""
    readme = (vendored_texmf_root() / "README.md").read_text(encoding="utf-8")
    for relative, expected in _RELEASE_DIGESTS.items():
        assert expected in readme, f"the README records no digest for {relative}"


def test_a_missing_tree_degrades_to_no_vendored_element(tmp_path: Path, monkeypatch) -> None:
    """An install without the tree still builds a usable search path rather
    than pointing TeX at a directory that is not there."""
    monkeypatch.setattr(
        "openphysics.capabilities.tex_inputs.vendored_texmf_root",
        lambda: tmp_path / "absent",
    )
    elements = _elements(texinputs_value("/work"))
    assert not any("vendored" in part for part in elements)
    assert elements[0] == "/work"
