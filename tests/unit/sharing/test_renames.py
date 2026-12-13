"""The deterministic rename form, fitted to the destination's name limit
(sharing.md §"Deterministic renames", ruling R47)."""

from __future__ import annotations

import os
import types
from pathlib import Path, PurePosixPath

import pytest

from openphysics.sharing import renames
from openphysics.sharing.reconcile import _first_free
from openphysics.sharing.renames import (
    NAME_LIMIT,
    fit_name,
    name_length,
    name_limit,
    rename_form,
    utf8_length,
)


def _bytes(path: str) -> int:
    return len(PurePosixPath(path).name.encode("utf-8"))


def test_a_name_that_fits_keeps_its_stem_whole() -> None:
    assert rename_form("write-up/intro.tex", "0123abcd", whole=False) == "write-up/intro_0123abcd.tex"
    assert rename_form("rec/calc.1_R1", "0123abcd", 2, whole=True) == "rec/calc.1_R1_0123abcd_2"


def test_a_long_stem_is_shortened_so_the_counter_and_the_suffix_stay_whole() -> None:
    path = "write-up/" + "n" * 247 + ".tex"

    first = rename_form(path, "0123abcd", whole=False)
    tenth = rename_form(path, "0123abcd", 10, whole=False)

    assert first == "write-up/" + "n" * 242 + "_0123abcd.tex"
    assert tenth == "write-up/" + "n" * 239 + "_0123abcd_10.tex"
    assert _bytes(first) == _bytes(tenth) == NAME_LIMIT


def test_a_directory_renamed_whole_shortens_its_whole_name() -> None:
    renamed = rename_form("a/" + "d.d" * 90, "0123abcd", whole=True)

    assert renamed.endswith("_0123abcd") and _bytes(renamed) == NAME_LIMIT
    assert PurePosixPath(renamed).name.startswith("d.d")


def test_a_stem_is_cut_between_characters() -> None:
    """A two-byte character never loses half its encoding."""
    fitted = fit_name("é" * 200, "_0123abcd.tex")

    assert fitted.endswith("_0123abcd.tex")
    assert name_length(fitted) <= NAME_LIMIT
    assert fitted[:-len("_0123abcd.tex")] == "é" * 121


def test_a_name_that_cannot_fit_keeps_its_stem_whole() -> None:
    """With no room for one character of the stem, the name comes back over the
    limit, which the install refuses as not representable."""
    suffix = "." + "x" * 250
    assert fit_name("a", "_0123abcd" + suffix) == "a_0123abcd" + suffix
    assert name_length(rename_form("a" + suffix, "0123abcd", whole=False)) > NAME_LIMIT


def test_the_limit_is_the_destinations_where_it_reports_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if hasattr(os, "pathconf"):
        assert name_limit(tmp_path) == os.pathconf(tmp_path, "PC_NAME_MAX")

    def unreported(directory: object, name: str) -> int:
        raise OSError("no limit reported")

    monkeypatch.setattr(renames.os, "pathconf", unreported, raising=False)
    assert name_limit(tmp_path) == NAME_LIMIT


def test_reconciliation_plans_its_renames_within_the_limit() -> None:
    """`_first_free` takes the fitted form, and its counter advances on a
    fitted candidate as on any other."""
    path = "write-up/" + "n" * 247 + ".tex"
    taken = {"write-up/" + "n" * 242 + "_0123abcd.tex"}

    free = _first_free(path, "0123abcd", lambda candidate: candidate in taken, whole=False)

    assert free == "write-up/" + "n" * 240 + "_0123abcd_2.tex"
    assert _bytes(free) == NAME_LIMIT


class _WindowsOs(types.ModuleType):
    """`os` as a Windows process sees it: `os.name` is `nt`, the rest as is."""

    name = "nt"

    def __init__(self, real: object) -> None:
        super().__init__("os")
        self._real = real

    def __getattr__(self, item: str) -> object:
        return getattr(self._real, item)


def test_every_collaborator_plans_the_same_rename(monkeypatch: pytest.MonkeyPatch) -> None:
    """A kept-both name reconciliation plans is measured in UTF-8 bytes against
    255 on every platform, so a Windows and a POSIX puller of one checkpoint
    record one name; only the destination's own measure varies (review round 1,
    S6)."""
    path = "write-up/" + "é" * 125 + ".tex"
    posix = rename_form(path, "0123abcd", whole=False)
    posix_free = _first_free(path, "0123abcd", lambda candidate: False, whole=False)

    monkeypatch.setattr(renames, "os", _WindowsOs(os))

    assert rename_form(path, "0123abcd", whole=False) == posix
    assert _first_free(path, "0123abcd", lambda candidate: False, whole=False) == posix_free
    assert _bytes(posix) <= NAME_LIMIT
    name = PurePosixPath(path).name
    assert name_length(name) == len(name) < utf8_length(name)
    assert rename_form(path, "0123abcd", whole=False, length=name_length) != posix
