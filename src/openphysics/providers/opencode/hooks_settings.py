"""Plugin registration for the OpenCode adapter.

OpenCode's only hook surface is an in-process TypeScript plugin, so registration
is one ``plugin`` entry in ``<root>/.opencode/opencode.json`` pointing at the
shim shipped inside the *installed* OpenPhysics package. The project therefore
carries no OpenPhysics JavaScript, and upgrading OpenPhysics upgrades the shim.
OpenCode applies no approval gate to a plugin, so registration is the whole
story: a registered-yet-silent hook is a delivery fault, not a pending approval.

The entry is written in OpenCode's ``[spec, options]`` form
(``core/v1/config/plugin.ts``; ``config/plugin.ts`` reads the pair back and
``plugin/index.ts`` hands the options to the plugin as the second argument of
``Plugin(input, options)``). The options carry the interpreter the shim spawns
the shared hook modules with — ``sys.executable`` of the install that composed
the project, the same interpreter ``mcp.openphysics.command[0]`` names. Passing
it in-band is what makes the seam self-consistent: the spec and the interpreter
are written by one call and both name the same install, so a move that
invalidates one invalidates the other and a recompose repairs both. The
alternative — having the shim re-read the config and lift the interpreter out of
the MCP entry — would make the hook seam depend on finding and parsing a file
whose location the plugin can only infer from its session directory.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..base import HookFiringSurface
from ..opencode_paths import project_opencode_config_path
from .config import (
    SHIM_TAIL_V1,
    OpenCodeConfigError,
    plugin_entry_options,
    plugin_entry_specifier,
    read_opencode_config,
)


#: Where the shim lives inside the installed package, relative to
#: ``openphysics/hooks/``. A ``.ts`` entry point is what OpenCode's plugin
#: loader and its Bun runtime expect.
SHIM_RELATIVE_PARTS: tuple[str, ...] = tuple(SHIM_TAIL_V1.split("/"))

#: The options key naming the interpreter the shim spawns the hook modules with.
PYTHON_OPTION = "python"


def packaged_shim_path() -> Path:
    """Absolute path to the hook shim inside the installed package."""
    from openphysics import hooks as hooks_package

    return Path(hooks_package.__file__).resolve().parent.joinpath(*SHIM_RELATIVE_PARTS)


def plugin_options(*, python: str | None = None) -> dict[str, Any]:
    """The options half of the ``plugin`` entry.

    ``python`` defaults to the interpreter of the process writing the config,
    which is by construction the one with ``openphysics`` importable — the same
    reasoning ``codex_hooks_settings._hook_command`` and the adapter's MCP
    command array already use.
    """
    return {PYTHON_OPTION: python or sys.executable}


def plugin_spec(shim_path: Path | None = None, *, python: str | None = None) -> list[Any]:
    """The ``plugin`` entry: ``[<file:// URL of the shim>, {python}]``.

    ``Path.as_uri`` produces the same form Node's ``pathToFileURL`` does, which
    matters because OpenCode dedupes local plugin specs on the exact file-URL
    string.
    """
    return [(shim_path or packaged_shim_path()).as_uri(), plugin_options(python=python)]


def interpreter_resolves(interpreter: str | None) -> bool:
    """Whether ``interpreter`` names something the shim can actually spawn.

    The shim hands the value to Node's ``spawn``, which resolves a bare command
    name through PATH, so a hand-written ``python`` is a working interpreter
    where one is on PATH and a missing file where none is. The same rule
    answers for the recorded option and for the ``OPENPHYSICS_HOOK_PYTHON``
    override the shim prefers over it.
    """
    if not interpreter:
        return False
    return os.path.isfile(interpreter) or shutil.which(interpreter) is not None


@dataclass(slots=True)
class PluginRegistration:
    """What this project's ``opencode.json`` says about the OpenPhysics plugin.

    Five independent facts, because they fail independently and a readiness row
    has to name which one went wrong:

    - ``entry_present`` — the ``plugin`` array holds an entry whose specifier is
      the ``file://`` URL of the shim inside *this* install.
    - ``disabled`` — a later entry disables what that entry loads, which only
      OpenCode 2's ``plugins`` removals do; the entry is still present.
    - ``shim_exists`` — that file is on disk. (It is package data; a wheel built
      without it, or a partial install, is the way it goes missing.)
    - ``interpreter`` — what the entry's options name, or ``None`` for an entry
      written before the options form (a bare string) or without the key.
    - ``interpreter_exists`` / ``interpreter_matches_install`` — whether that
      value still resolves to something spawnable, and whether it is the
      interpreter running now. A recorded interpreter that no longer resolves
      is a plugin that loads and whose every hook then no-ops: registered, and
      silent.
    """

    entry_present: bool = False
    disabled: bool = False
    shim_exists: bool = False
    interpreter: str | None = None
    interpreter_exists: bool = False
    interpreter_matches_install: bool = False

    @property
    def usable(self) -> bool:
        """Whether the entry, the plugin it names and the interpreter its
        options name are all in place: what the plugin needs to spawn its
        hooks. Whether a later entry disables the plugin is ``disabled``'s
        to say, and is not read here."""
        return self.entry_present and self.shim_exists and self.interpreter_exists


def plugin_registration(project_root: Path) -> PluginRegistration:
    """Read ``<project_root>/.opencode/opencode.json`` and report the registration.

    Read-only and total: a missing, unreadable, or unparseable config reports an
    absent registration rather than raising, because every caller is a
    diagnostic.
    """
    shim = packaged_shim_path()
    try:
        config = read_opencode_config(project_opencode_config_path(project_root))
    except (OpenCodeConfigError, OSError):
        return PluginRegistration(shim_exists=shim.is_file())

    entries = config.get("plugin")
    if isinstance(entries, str):
        entries = [entries]
    elif not isinstance(entries, list):
        entries = []

    wanted = shim.as_uri()
    entry = next(
        (item for item in entries if plugin_entry_specifier(item) == wanted),
        None,
    )
    if entry is None:
        return PluginRegistration(shim_exists=shim.is_file())

    interpreter = plugin_entry_options(entry).get(PYTHON_OPTION)
    interpreter = interpreter if isinstance(interpreter, str) and interpreter else None
    return PluginRegistration(
        entry_present=True,
        shim_exists=shim.is_file(),
        interpreter=interpreter,
        interpreter_exists=interpreter_resolves(interpreter),
        interpreter_matches_install=interpreter == sys.executable,
    )


def plugin_registered(project_root: Path) -> bool:
    """Whether this project's config registers the OpenPhysics shim.

    Registration is the entry plus the file it names: those are the two facts
    that decide whether OpenCode loads our code at all. The options' interpreter
    is deliberately *not* folded in — an entry that loads with an interpreter
    that has since moved is precisely a registered-yet-silent hook, which is the
    state the firing verdict exists to name. The adapter's readiness row reports
    the interpreter separately, off :func:`plugin_registration`.
    """
    registration = plugin_registration(project_root)
    return registration.entry_present and registration.shim_exists


def hook_firing_surface(project_root: Path) -> HookFiringSurface:
    """OpenCode's half of the attribution-hook firing diagnostic.

    ``trust`` is ``"trusted"`` unconditionally: OpenCode has no plugin approval
    gate, so there is no second state to be in once the entry is registered.
    """
    return HookFiringSurface(
        registered=plugin_registered(project_root),
        trust="trusted",
        not_firing_message=(
            "The OpenPhysics plugin is registered in .opencode/opencode.json "
            "but is not stamping subagent ids — subagent briefs carry no "
            "per-subagent id, and the shared active-brief slot admits one "
            "id-less subagent at a time, so a second parallel subagent's "
            "get_brief is refused."
        ),
        not_firing_remedy=(
            "Re-run the OpenCode setup action to rewrite the plugin entry and "
            "the interpreter it spawns the hooks with, then start a new "
            "OpenCode session."
        ),
        untrusted_message="",
        untrusted_remedy="",
        not_firing_title="The OpenPhysics OpenCode plugin is not firing",
        not_firing_body=(
            "Recent subagent briefs carried no injected per-subagent id: the "
            "OpenPhysics plugin is registered in .opencode/opencode.json but is "
            "not stamping ids. OpenCode dispatches subagents in parallel, and "
            "the shared active-brief slot admits one id-less subagent at a "
            "time, so a second parallel subagent's get_brief is refused. Either "
            "tell the orchestrating agent to dispatch subagents sequentially, "
            "or re-run the OpenCode setup action and start a new session."
        ),
        untrusted_title="",
        untrusted_body="",
    )
