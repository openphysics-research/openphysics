r"""The ``TEXINPUTS`` every TeX child OpenPhysics spawns is given.

Papers fetched from arXiv were compiled against a full TeX Live. A user's
install often is not one, and a paper that cannot compile cannot be indexed by
the compile probes and cannot be recompiled by `compile_latex` — the dominant
failure class in the field. OpenPhysics therefore ships a small additive TeX
tree (`openphysics/vendored_texmf/`) and appends it to the search path.

Appends, not prepends. The order below is normative and empirically pinned:

    <main dir> : <ambient TEXINPUTS or empty> : <vendored>//

kpathsea reads the elements left to right and expands the *empty* element into
the user's whole default search tree — `TEXMFHOME`, the TeX Live database, the
lot. Putting that marker ahead of the vendored entry is what makes a user's own
copy of a file win over ours; with the vendored entry written first it shadows
the user's copy instead. Both directions were verified by compiling.
"""

from __future__ import annotations

import os
from pathlib import Path


def vendored_texmf_root() -> Path:
    """The shipped TeX tree's root directory (package data)."""
    from ..skills.roots import builtin_root

    return builtin_root("vendored_texmf")[0]


def texinputs_value(main_dir: str | Path, ambient: str = "") -> str:
    """The ``TEXINPUTS`` string for a TeX child working out of ``main_dir``.

    ``main_dir`` comes first so a paper's own files — and a sibling it
    `\\input`s by bare name from a subdirectory — resolve ahead of anything
    installed. Then the default-expansion marker, then the vendored tree with
    the recursive `//` suffix.
    """
    root = vendored_texmf_root()
    # `//` is kpathsea's own recursive-search suffix, spelled the same way on
    # every platform — it is not a path separator and does not become `\\` on
    # Windows.
    vendored = f"{root.as_posix()}//" if os.path.isdir(root) else ""
    return os.pathsep.join([str(main_dir), ambient, vendored])


def apply_texinputs(env: dict[str, str], main_dir: str | Path) -> dict[str, str]:
    """Set ``TEXINPUTS`` on ``env`` in place, preserving what it already had."""
    env["TEXINPUTS"] = texinputs_value(main_dir, env.get("TEXINPUTS", ""))
    return env
