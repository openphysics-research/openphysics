"""The deterministic rename form, fitted to a name limit.

A kept-both file or directory, and a path the destination cannot hold as it is,
take a name derived from their source checkpoint: `<stem>_<c8><suffix>` for a
file, `<name>_<c8>` for a directory renamed whole, `_<n>` from 2 while the name
is taken. A derived name keeps the longest prefix of its stem that fits a name
limit, so `_<c8>`, `_<n>` and the suffix stay whole (ruling R47).
Reconciliation plans within 255 bytes of UTF-8 on every platform, so every
collaborator derives the same name; the install fits its own renames and
projections to its destination's limit, measured as the destination measures.

The sharing contract's § Deterministic renames and § Destination filesystem
constraints own these rules.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath

#: The name limit where the destination reports none, and the one
#: reconciliation plans its renames within.
NAME_LIMIT = 255


def utf8_length(name: str) -> int:
    """The bytes of a name's UTF-8 encoding: the measure reconciliation plans
    its renames with on every platform."""
    return len(name.encode("utf-8", "surrogatepass"))


def name_length(name: str) -> int:
    """A name's length as the destination counts it against its limit.

    UTF-16 code units where the destination is Windows, the bytes of the name's
    UTF-8 encoding elsewhere.
    """
    if os.name == "nt":
        return len(name.encode("utf-16-le", "surrogatepass")) // 2
    return utf8_length(name)


def name_limit(directory: Path) -> int:
    """The name limit of the file system holding ``directory``.

    `os.pathconf`'s `PC_NAME_MAX` where the platform and the file system report
    one, `NAME_LIMIT` otherwise.
    """
    pathconf = getattr(os, "pathconf", None)
    if pathconf is None:
        return NAME_LIMIT
    try:
        limit = pathconf(directory, "PC_NAME_MAX")
    except (OSError, ValueError):
        return NAME_LIMIT
    return limit if isinstance(limit, int) and limit > 0 else NAME_LIMIT


def fit_name(
    stem: str,
    tail: str,
    limit: int = NAME_LIMIT,
    *,
    length: Callable[[str], int] = utf8_length,
) -> str:
    """``stem + tail`` with the stem cut to the longest prefix whose name's
    ``length`` fits ``limit``.

    The prefix keeps one character at least. Where even one character does not
    fit, the name is ``stem + tail`` unshortened, which is longer than the limit
    and so not representable.
    """
    name = stem + tail
    if length(name) <= limit:
        return name
    room = limit - length(tail)
    kept = 0
    used = 0
    for character in stem:
        size = length(character)
        if used + size > room:
            break
        used += size
        kept += 1
    if kept == 0:
        return name
    return stem[:kept] + tail


def rename_form(
    path: str,
    c8: str,
    counter: int = 1,
    *,
    whole: bool,
    limit: int = NAME_LIMIT,
    length: Callable[[str], int] = utf8_length,
) -> str:
    """The deterministic rename of ``path``'s last component.

    `<name>_<c8>` for a directory renamed whole, `<stem>_<c8><suffix>` for a
    file, split by `Path.stem` and `Path.suffix`, with `_<counter>` from 2 —
    the stem shortened, where the name's ``length`` would exceed ``limit``, by
    `fit_name`. The defaults are reconciliation's; the install passes its
    destination's limit and `name_length`.
    """
    pure = PurePosixPath(path)
    stem, suffix = (pure.name, "") if whole else (pure.stem, pure.suffix)
    tail = f"_{c8}{'' if counter == 1 else f'_{counter}'}{suffix}"
    name = fit_name(stem, tail, limit, length=length)
    return name if str(pure.parent) == "." else f"{pure.parent.as_posix()}/{name}"


__all__ = ["NAME_LIMIT", "fit_name", "name_length", "name_limit", "rename_form", "utf8_length"]
