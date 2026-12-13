"""Plugin registration for the OpenCode 2 implementation.

OpenCode 2 loads a plugin definition from a directory (``config/plugin/
source.ts``: a configured local plugin must be a directory, and ``Host.resolve``
finds ``server.ts`` in it), so registration is one ``plugins`` entry in
``<root>/.opencode/opencode.json`` of the form ``{package, options}``: the
``file://`` URL of ``hooks/_shim/opencode/v2/`` inside the *installed*
OpenPhysics package, and the interpreter the plugin spawns the shared hook
modules with, which OpenCode hands the plugin as ``ctx.options``. As on OpenCode
1, the project carries no OpenPhysics JavaScript, upgrading OpenPhysics upgrades
the plugin, and OpenCode applies no approval gate to it.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any

from ...base import HookFiringSurface
from ...opencode_paths import (
    project_opencode_config_jsonc_path,
    project_opencode_config_path,
)
from .. import hooks_settings as _v1
from ..config import (
    SHIM_TAIL_V2,
    JsoncSiblingRead,
    OpenCodeConfigError,
    plugins_entry_options,
    read_jsonc_sibling,
    read_opencode_config,
)
from ..hooks_settings import (
    PYTHON_OPTION,
    PluginRegistration,
    interpreter_resolves,
    plugin_options,
)
from .config import layered_plugins_entries, plugins_verdict


#: Where the plugin directory lives inside the installed package, relative to
#: ``openphysics/hooks/``.
PLUGIN_RELATIVE_PARTS: tuple[str, ...] = tuple(SHIM_TAIL_V2.split("/"))

#: The entry point OpenCode 2 resolves inside the directory.
PLUGIN_ENTRYPOINT = "server.ts"


def packaged_plugin_dir() -> Path:
    """Absolute path to the OpenCode 2 plugin directory inside the installed package."""
    from openphysics import hooks as hooks_package

    return Path(hooks_package.__file__).resolve().parent.joinpath(*PLUGIN_RELATIVE_PARTS)


def plugin_spec(*, python: str | None = None) -> dict[str, Any]:
    """The ``plugins`` entry: ``{package: <file:// URL of the directory>, options: {python}}``."""
    return {
        "package": packaged_plugin_dir().as_uri(),
        "options": plugin_options(python=python),
    }


def plugin_registration(
    project_root: Path, *, sibling: JsoncSiblingRead | None = None
) -> PluginRegistration:
    """Read ``<project_root>/.opencode/opencode.json`` and its sibling
    ``opencode.jsonc``, and report the registration.

    The facts of :class:`PluginRegistration`, over the OpenCode 2 entries of
    both layers in the order OpenCode applies them
    (:func:`layered_plugins_entries`): ``entry_present`` is an entry whose
    package is the ``file://`` URL of the plugin directory inside *this*
    install, whether or not a removal follows it, and the interpreter is the
    last such entry's; ``disabled`` is a later removal of the plugin's id that
    no later entry undoes; ``shim_exists`` is that directory's ``server.ts``
    being on disk. ``sibling`` is the sibling as a caller already read it;
    without it the sibling is read here. Read-only and total.
    """
    entrypoint = packaged_plugin_dir() / PLUGIN_ENTRYPOINT
    try:
        config = read_opencode_config(project_opencode_config_path(project_root))
    except (OpenCodeConfigError, OSError):
        return PluginRegistration(shim_exists=entrypoint.is_file())
    if sibling is None:
        sibling = read_jsonc_sibling(project_opencode_config_jsonc_path(project_root))

    verdict = plugins_verdict(
        layered_plugins_entries(config, sibling.data), packaged_plugin_dir().as_uri()
    )
    if verdict.entry is None:
        return PluginRegistration(shim_exists=entrypoint.is_file())

    interpreter = plugins_entry_options(verdict.entry).get(PYTHON_OPTION)
    interpreter = interpreter if isinstance(interpreter, str) and interpreter else None
    return PluginRegistration(
        entry_present=True,
        disabled=verdict.disabled,
        shim_exists=entrypoint.is_file(),
        interpreter=interpreter,
        interpreter_exists=interpreter_resolves(interpreter),
        interpreter_matches_install=interpreter == sys.executable,
    )


def plugin_registered(
    project_root: Path, *, sibling: JsoncSiblingRead | None = None
) -> bool:
    """Whether this project's config registers the OpenPhysics plugin: an
    entry that is present and not disabled, plus the directory it names, the
    interpreter reported separately. ``sibling`` is as for
    :func:`plugin_registration`."""
    registration = plugin_registration(project_root, sibling=sibling)
    return (
        registration.entry_present
        and not registration.disabled
        and registration.shim_exists
    )


def hook_firing_surface(project_root: Path) -> HookFiringSurface:
    """OpenCode's half of the firing diagnostic, registered over the OpenCode 2
    entry; the copy is the OpenCode 1 surface's."""
    return dataclasses.replace(
        _v1.hook_firing_surface(project_root),
        registered=plugin_registered(project_root),
    )


__all__ = [
    "PLUGIN_ENTRYPOINT",
    "PLUGIN_RELATIVE_PARTS",
    "PYTHON_OPTION",
    "PluginRegistration",
    "hook_firing_surface",
    "interpreter_resolves",
    "packaged_plugin_dir",
    "plugin_options",
    "plugin_registered",
    "plugin_registration",
    "plugin_spec",
]
