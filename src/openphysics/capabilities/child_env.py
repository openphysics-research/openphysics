"""The environment a capability's child process is allowed to see.

OpenPhysics daemons are launched from the researcher's own shell, so the
ambient environment routinely carries API keys, cloud credentials, and agent
tokens that have nothing to do with running a CAS or a LaTeX pass. A computed
expression reaches the child's language, and several of those languages can
read their own environment — so the whole parent environment is more than any
of these children needs.

`child_environment` starts from nothing and adds back only what a child needs
to start, find its own installation, resolve a licence, and write temporary
files. Callers layer their capability-specific variables on top.

Names are matched case-insensitively because Windows environment variables are
case-insensitive, and the resulting keys keep the spelling the OS gave them.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

# Present on every platform: the search path, the account's own directories,
# locale, and temporary space.
_BASE = (
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_NUMERIC",
    "PATH",
    "TMPDIR",
    "TZ",
    "USER",
    "LOGNAME",
)

# Without these a Windows process typically fails to start at all: the loader,
# the account's profile directories, and temporary space all live here.
_WINDOWS = (
    "ALLUSERSPROFILE",
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PUBLIC",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
)

# Where a native toolchain looks for shared libraries. Maple in particular
# cannot load its kernel without the platform variable for its bindir.
_LIBRARY_PATH = (
    "DYLD_FALLBACK_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "LD_LIBRARY_PATH",
)

# Licensed toolchains resolve entitlement through these. Dropping them turns a
# working Maple or Mathematica into a licence error on the user's machine, so
# they are part of the contract rather than an optional extra.
_LICENSING = (
    "LM_LICENSE_FILE",
    "LM_PROJECT",
    "MAPLE",
    "MAPLE_LICENSE_FILE",
    "MATHEMATICA_BASE",
    "MATHEMATICA_USERBASE",
    "MATHLM",
    "WOLFRAM_BASE",
    "WOLFRAM_INSTALLATION_DIRECTORY",
    "WOLFRAM_LICENSE_FILE",
    "WOLFRAM_USERBASE",
    "WOLFRAMSCRIPT_CONFIGURATIONPATH",
)

# These select a local Wolfram installation/kernel for ``wolframscript``. They
# are not general licensing variables: retaining them for every capability
# child would weaken the shared allowlist, so only Mathematica asks for them
# below. ``WOLFRAM_INSTALLATION_DIRECTORY`` is already shared as a documented
# licensing/install-root variable in ``_LICENSING``.
_MATHEMATICA_ONLY = (
    "WOLFRAMSCRIPT_KERNELPATH",
    "MATHEMATICA_HOME",
    "WOLFRAM_HOME",
)

# kpathsea's search configuration. A researcher with a personal style tree sets
# these, and a compile that ignored them would silently lose their packages.
_TEX = (
    "BIBINPUTS",
    "BSTINPUTS",
    "MAX_PRINT_LINE",
    "OSFONTDIR",
    "TEXCONFIG",
    "TEXFORMATS",
    "TEXINPUTS",
    "TEXMF",
    "TEXMFCACHE",
    "TEXMFCNF",
    "TEXMFCONFIG",
    "TEXMFHOME",
    "TEXMFLOCAL",
    "TEXMFVAR",
    "TEXPOOL",
)

ALLOWED_CHILD_ENV_NAMES: frozenset[str] = frozenset(
    name.upper()
    for group in (_BASE, _WINDOWS, _LIBRARY_PATH, _LICENSING, _TEX)
    for name in group
)


def child_environment(
    overrides: Mapping[str, str] | None = None,
    *,
    source: Mapping[str, str] | None = None,
    extra_allowed: Iterable[str] | None = None,
) -> dict[str, str]:
    """The allowlisted environment for a capability child process.

    ``overrides`` are applied after filtering, so a capability can always set
    its own variables (Maple's ``MAPLE``, a computed library path) regardless
    of what the parent environment held.
    """

    ambient = os.environ if source is None else source
    allowed = ALLOWED_CHILD_ENV_NAMES
    if extra_allowed is not None:
        allowed = allowed | frozenset(name.upper() for name in extra_allowed)
    if sys.platform != "win32":
        # A POSIX child that inherits Windows-only names gains nothing, and the
        # narrower environment keeps the fixtures honest across platforms.
        allowed = allowed - frozenset(_WINDOWS) | frozenset({"TEMP", "TMP"})
    environment = {
        name: value for name, value in ambient.items() if name.upper() in allowed
    }
    if overrides:
        environment.update(overrides)
    return environment


def mathematica_child_environment(
    overrides: Mapping[str, str] | None = None,
    *,
    temporary_directory: Path | None = None,
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The allowlisted environment for a Mathematica child process.

    The Mathematica-only route variables determine which local Wolfram product
    and kernel the launcher starts, but are neither needed nor appropriate for
    unrelated capability children.
    """

    environment = child_environment(
        overrides,
        source=source,
        extra_allowed=_MATHEMATICA_ONLY,
    )
    if temporary_directory is not None:
        names = ("TMPDIR", "TEMP", "TMP")
        environment = {k: v for k, v in environment.items() if k.upper() not in names}
        environment.update(dict.fromkeys(names, str(temporary_directory)))
        environment["OPENPHYSICS_WOLFRAM_TEMP"] = str(temporary_directory)
    return environment
