"""The keys the OpenCode 2 implementation owns in ``.opencode/opencode.json``.

OpenCode 2 reads MCP servers under ``mcp.servers.<name>`` and plugins from the
``plugins`` array (``mcp-servers.mdx``, ``plugins.mdx``), so the adapter owns
``mcp.servers.openphysics`` and one ``plugins`` entry, written by the same
key-scoped read-modify-write the OpenCode 1 writer uses: every other key is
preserved, the sibling ``opencode.jsonc`` is never written, and a JSONC file is
edited in place, or, where OpenPhysics could not update its own entries — the
editor refusing the change or the write the file — left alone with the edits
to make by hand.

The OpenPhysics server entry sets ``codemode: false``, so the OpenPhysics tools
stay on the model's native tool list where the composed text names them, and a
``timeout`` object whose ``execution`` is the per-call budget. The plugin entry
is ``{package, options}``: the ``file://`` URL of the plugin directory inside
the installed package, and the interpreter the plugin spawns the hook modules
with.

The JSONC reader, editor and writer, the ``instructions`` helpers and the
error types are the OpenCode 1 module's; this module adds the OpenCode 2 merge
and its hand edits, and :func:`write_opencode_config` passes both to the
shared writer, so the OpenCode 2 writer never writes the OpenCode 1 merge.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

from ..config import (
    DEFAULT_MCP_TIMEOUT_MS,
    EXPECTED_LIST_OR_STRING,
    EXPECTED_OBJECT,
    JSONC_COMMENTS,
    JSONC_TRAILING_COMMAS,
    MCP_SERVER_KEY,
    MCP_SERVER_MODULE,
    mcp_hand_edit,
    merge_mcp_entry,
    OPENPHYSICS_INSTRUCTIONS_PREFIX,
    PLUGIN_ID,
    PLUGINS_KEY,
    SHIM_TAIL_V2,
    JsoncSiblingRead,
    OpenCodeConfigError,
    OpenCodeConfigNeedsManualEditError,
    OpenCodeConfigRead,
    OpenCodeOwnedKeyShapeError,
    UnterminatedCommentError,
    _array_edit,
    _instructions_and_other_form_edits,
    _owned_mapping,
    _remove_openphysics_instructions,
    _tail_matches,
    hand_edit_list,
    is_openphysics_instructions_entry,
    is_openphysics_v2_plugin_entry,
    json_kind,
    manual_edit_message,
    openphysics_instructions_entries,
    plugins_entry_options,
    plugins_entry_package,
    plugins_removal_selector,
    read_jsonc_sibling,
    read_opencode_config,
    read_opencode_config_source,
    selector_selects_openphysics,
    render_opencode_config,
    rendered_major,
    strip_jsonc,
    strip_openphysics_entries,
)
from ..config import write_opencode_config_reporting as _write_shared


#: JSON keys the adapter owns at the top level of the file.
OWNED_TOP_LEVEL_KEYS = ("mcp", PLUGINS_KEY)

#: OpenCode 2's own connection and tool-listing budgets, in milliseconds, which
#: the entry restates so the timeout object is whole (``mcp-servers.mdx``).
STARTUP_TIMEOUT_MS = 30_000
CATALOG_TIMEOUT_MS = 30_000


def openphysics_mcp_entry(
    *,
    command: list[str],
    timeout_ms: int = DEFAULT_MCP_TIMEOUT_MS,
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The ``mcp.servers.openphysics`` entry.

    ``command`` is the whole argv, interpreter first. ``codemode: false`` keeps
    the OpenPhysics tools native; ``timeout.execution`` is the per-call budget,
    without which each call falls to OpenCode 2's own 12-hour default.
    """
    entry: dict[str, Any] = {
        "type": "local",
        "command": list(command),
        "disabled": False,
        "codemode": False,
        "timeout": {
            "startup": STARTUP_TIMEOUT_MS,
            "catalog": CATALOG_TIMEOUT_MS,
            "execution": int(timeout_ms),
        },
    }
    if environment:
        entry["environment"] = dict(environment)
    return entry


def openphysics_entry_of(config: Mapping[str, Any]) -> dict[str, Any] | None:
    """The ``mcp.servers.openphysics`` entry of a parsed config, or ``None``."""
    mcp = config.get("mcp")
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    entry = servers.get(MCP_SERVER_KEY) if isinstance(servers, dict) else None
    return entry if isinstance(entry, dict) else None


def plugins_values(config: Mapping[str, Any]) -> list[Any]:
    """The ``plugins`` array's entries; ``[]`` for a shape OpenCode 2 cannot read."""
    current = config.get(PLUGINS_KEY)
    if isinstance(current, str):
        return [current]
    if isinstance(current, list):
        return list(current)
    return []


#: The two layers a project's ``plugins`` entries come from, in the order
#: OpenCode 2 applies them: ``.opencode/opencode.json``, then its sibling
#: ``.opencode/opencode.jsonc``.
CONFIG_LAYER = "opencode.json"
SIBLING_LAYER = "opencode.jsonc"


class LayeredEntry(NamedTuple):
    """One ``plugins`` entry and the layer it came from."""

    layer: str
    entry: Any


def layered_plugins_entries(
    config: Mapping[str, Any], sibling: Any
) -> list[LayeredEntry]:
    """The ``plugins`` entries of the project's two layers, in the order
    OpenCode 2 applies them: ``config``'s (``opencode.json``), then
    ``sibling``'s (the parsed ``opencode.jsonc``), a bare string counting as
    one entry (:func:`plugins_values`). A sibling that is not an object —
    one that could not be read or parsed is ``None`` — contributes no entry.
    """
    layered = [LayeredEntry(CONFIG_LAYER, entry) for entry in plugins_values(config)]
    if isinstance(sibling, Mapping):
        layered.extend(LayeredEntry(SIBLING_LAYER, entry) for entry in plugins_values(sibling))
    return layered


@dataclass(frozen=True)
class PluginsVerdict:
    """What a sequence of ``plugins`` entries does to the plugin a package
    names (:func:`plugins_verdict`).

    ``entry`` is the last entry naming the package, or ``None``; ``disabled``
    says a removal after it leaves the plugin disabled, and ``removal`` is
    the removal that decides, as written, with its layer.
    """

    entry: Any = None
    disabled: bool = False
    removal: LayeredEntry | None = None


def plugins_verdict(entries: Sequence[LayeredEntry], package: str) -> PluginsVerdict:
    """Apply ``entries`` in order to the plugin ``package`` names.

    Entries apply in order (``plugin/supervisor.ts``): an entry naming
    ``package`` loads and enables it; a removal whose selector matches the
    OpenPhysics plugin's id disables it; and a later non-removal entry that
    selects the id rather than naming a package — the id itself, ``*``, or a
    ``<prefix>.*`` wildcard the id matches — enables it again. A removal
    before the entry naming ``package`` disables nothing; of several removals
    after the last enabling entry, the last decides.
    """
    loaded: Any = None
    enabled = False
    removal: LayeredEntry | None = None
    for layered in entries:
        entry = layered.entry
        selector = plugins_removal_selector(entry)
        if selector is not None:
            if selector_selects_openphysics(selector):
                enabled = False
                if loaded is not None:
                    removal = layered
            continue
        if plugins_entry_package(entry) == package:
            loaded = entry
            enabled = True
            removal = None
            continue
        # A non-removal entry, in either form (``source.ts`` turns
        # ``{package, options}`` into the same operation as a bare string),
        # whose target selects the id rather than naming our package.
        target = plugins_entry_package(entry)
        if target is not None and selector_selects_openphysics(target) and loaded is not None:
            enabled = True
            removal = None
    disabled = loaded is not None and not enabled
    return PluginsVerdict(entry=loaded, disabled=disabled, removal=removal if disabled else None)


def stale_plugin_entry(config: Mapping[str, Any], spec: Any) -> str | None:
    """A ``plugins`` entry naming *an* OpenPhysics plugin directory other than
    the one ``spec`` names — what an entry written by a previous install looks
    like after OpenPhysics moves."""
    wanted = plugins_entry_package(spec)
    for entry in plugins_values(config):
        package = plugins_entry_package(entry)
        if (
            package is not None
            and package != wanted
            and _tail_matches(package, SHIM_TAIL_V2)
        ):
            return package
    return None


def apply_openphysics_keys(
    config: dict[str, Any],
    *,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> dict[str, Any]:
    """Return ``config`` with the OpenCode 2 owned keys set, everything else intact.

    The OpenPhysics entries of the OpenCode 1 form are removed first
    (:func:`strip_openphysics_entries`). The writer merges the managed fields
    of ``mcp.servers.openphysics``, and the ``plugins`` array holds our entry exactly once, in the place
    of the first entry naming an OpenPhysics plugin directory by its tail;
    every other entry, removals included, stays where it is. An ``instructions``
    entry of ours from an earlier install is dropped, as the OpenCode 1 writer
    drops it.

    A value under an owned key that this writer cannot merge into — an ``mcp``
    or ``mcp.servers`` that is not an object, a ``plugins`` that is neither a
    list nor a string, a non-object ``mcp.servers.openphysics`` — raises
    :class:`OpenCodeOwnedKeyShapeError` rather than being replaced, as the
    OpenCode 1 merge refuses.
    """
    updated = strip_openphysics_entries(config, major=1)

    mcp = _owned_mapping(updated, "mcp")
    servers = mcp.get("servers")
    if servers is None:
        servers = {}
    elif not isinstance(servers, dict):
        raise OpenCodeOwnedKeyShapeError(
            f"mcp.servers holds a {type(servers).__name__}, not an object; the "
            "OpenPhysics keys were not written.",
            key="mcp.servers",
            found=json_kind(servers),
            expected=EXPECTED_OBJECT,
        )
    existing_entry = servers.get(MCP_SERVER_KEY)
    if existing_entry is not None and not isinstance(existing_entry, dict):
        raise OpenCodeOwnedKeyShapeError(
            f"mcp.servers.{MCP_SERVER_KEY} holds a "
            f"{type(existing_entry).__name__}, not a server object; the "
            "OpenPhysics keys were not written.",
            key=f"mcp.servers.{MCP_SERVER_KEY}",
            found=json_kind(existing_entry),
            expected=EXPECTED_OBJECT,
        )
    servers = dict(servers)
    servers[MCP_SERVER_KEY] = merge_mcp_entry(existing_entry, mcp_entry)
    mcp["servers"] = servers
    updated["mcp"] = mcp

    _remove_openphysics_instructions(updated)
    updated[PLUGINS_KEY] = _with_plugins_entry(updated, plugin_target)
    return updated


def _with_plugins_entry(config: dict[str, Any], entry: Any) -> list[Any]:
    """``config["plugins"]`` holding our entry exactly once, order preserved.

    Ours is matched by the package's path tail, so the entry a moved install
    left is replaced in place rather than kept beside the new one; a removal is
    never ours.
    """
    current = config.get(PLUGINS_KEY)
    if isinstance(current, str):
        values: list[Any] = [current]
    elif isinstance(current, list):
        values = list(current)
    elif current is None:
        values = []
    else:
        raise OpenCodeOwnedKeyShapeError(
            f"{PLUGINS_KEY} holds a {type(current).__name__}, not a list; the "
            "OpenPhysics keys were not written.",
            key=PLUGINS_KEY,
            found=json_kind(current),
            expected=EXPECTED_LIST_OR_STRING,
        )
    seen_owned = False
    result: list[Any] = []
    for value in values:
        if is_openphysics_v2_plugin_entry(value):
            if seen_owned:
                continue
            seen_owned = True
            result.append(entry)
            continue
        result.append(value)
    if not seen_owned:
        result.append(entry)
    return result


def hand_edits(
    config: Mapping[str, Any],
    *,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> str:
    """The edits the OpenCode 2 writer would have made to ``config``, for a
    person to make by hand: one server set under ``mcp.servers``, one entry
    added to (or updated in) ``plugins``, our stale ``instructions`` entry
    removed, and the OpenCode 1 form's OpenPhysics entries removed where the
    file carries them. The one text the readiness rows, the render report and
    the writer's refusal carry; see :func:`..config.hand_edits`.
    """
    edits = [
        mcp_hand_edit(openphysics_entry_of(config), mcp_entry, "mcp.servers"),
        _array_edit(
            dict(config),
            PLUGINS_KEY,
            plugin_target,
            matches=is_openphysics_v2_plugin_entry,
        ),
    ]
    edits.extend(_instructions_and_other_form_edits(config, other_major=1))
    return hand_edit_list(edits)


def _manual_edit_message(
    path: Path,
    source: OpenCodeConfigRead,
    *,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> str:
    """The OpenCode 2 writer's hand-edit refusal for ``source``."""
    return manual_edit_message(
        path, hand_edits(source.data, mcp_entry=mcp_entry, plugin_target=plugin_target)
    )


def write_opencode_config(
    project_root: Path,
    *,
    config_root: Path | None = None,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> tuple[Path, str]:
    """Write the OpenCode 2 owned keys into ``<config_root>/.opencode/opencode.json``:
    :func:`write_opencode_config_reporting`'s path and hash."""
    path, content_hash, _wrote = write_opencode_config_reporting(
        project_root,
        config_root=config_root,
        mcp_entry=mcp_entry,
        plugin_target=plugin_target,
    )
    return path, content_hash


def write_opencode_config_reporting(
    project_root: Path,
    *,
    config_root: Path | None = None,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> tuple[Path, str, bool]:
    """Write the OpenCode 2 owned keys into ``<config_root>/.opencode/opencode.json``,
    and answer whether the file was written.

    The shared writer with this module's merge and manual-edit message; see
    :func:`openphysics.providers.opencode.config.write_opencode_config_reporting`.
    """
    return _write_shared(
        project_root,
        config_root=config_root,
        mcp_entry=mcp_entry,
        plugin_target=plugin_target,
        apply=apply_openphysics_keys,
        manual_edit=_manual_edit_message,
    )


__all__ = [
    "CATALOG_TIMEOUT_MS",
    "CONFIG_LAYER",
    "DEFAULT_MCP_TIMEOUT_MS",
    "JSONC_COMMENTS",
    "JSONC_TRAILING_COMMAS",
    "MCP_SERVER_KEY",
    "MCP_SERVER_MODULE",
    "OPENPHYSICS_INSTRUCTIONS_PREFIX",
    "OWNED_TOP_LEVEL_KEYS",
    "PLUGIN_ID",
    "PLUGINS_KEY",
    "SIBLING_LAYER",
    "STARTUP_TIMEOUT_MS",
    "JsoncSiblingRead",
    "LayeredEntry",
    "OpenCodeConfigError",
    "OpenCodeConfigNeedsManualEditError",
    "OpenCodeConfigRead",
    "OpenCodeOwnedKeyShapeError",
    "UnterminatedCommentError",
    "apply_openphysics_keys",
    "hand_edits",
    "is_openphysics_instructions_entry",
    "is_openphysics_v2_plugin_entry",
    "layered_plugins_entries",
    "openphysics_entry_of",
    "openphysics_instructions_entries",
    "openphysics_mcp_entry",
    "plugins_entry_options",
    "plugins_entry_package",
    "plugins_values",
    "plugins_verdict",
    "PluginsVerdict",
    "read_jsonc_sibling",
    "read_opencode_config",
    "read_opencode_config_source",
    "render_opencode_config",
    "rendered_major",
    "stale_plugin_entry",
    "strip_jsonc",
    "strip_openphysics_entries",
    "write_opencode_config",
    "write_opencode_config_reporting",
]
