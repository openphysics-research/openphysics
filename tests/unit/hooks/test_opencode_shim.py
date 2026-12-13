"""The packaged OpenCode plugins, read as text.

Two plugins ship under ``hooks/_shim/opencode/``: the OpenCode 1 shim
``plugin.ts``, the OpenCode 2 plugin directory ``v2/`` (``server.ts`` and the
type-only ``types.ts``), and ``common.ts`` beside ``plugin.ts``, which both
import. OpenCode imports them directly under Bun; this repo has no TypeScript
toolchain for them and no ``node_modules``, so what can be pinned here is what
the files *say* — and the things worth pinning are exactly the ones that would
otherwise drift silently against Python:

- the tool-name lists, which are literal in ``common.ts`` because a plugin
  cannot read ``providers/_attribution.py``;
- the hook names and hook modules, which are the D12 mapping;
- the constraints each OpenCode loader imposes (OpenCode 1: one export from the
  entry file; OpenCode 2: a default ``{ id, setup }``; both: nothing imported
  that is not a Node builtin, a sibling ``.ts`` module, or a type).

Runtime behaviour is executed under Node by ``opencode_shim_runtime.mjs`` and
``opencode_v2_runtime.mjs``.
"""

from __future__ import annotations

import re
from pathlib import Path

from openphysics.providers._attribution import (
    ATTRIBUTION_TOOL_IDS,
    SESSION_IDENTITY_TOOL_IDS,
    opencode_tool_name,
)
from openphysics.providers.opencode.hooks_settings import packaged_shim_path


SHIM = packaged_shim_path()
COMMON = SHIM.with_name("common.ts")
V2 = SHIM.parent / "v2"
SERVER = V2 / "server.ts"
TYPES = V2 / "types.ts"

#: Every hook module the mapping spawns; both plugins spawn all of them.
HOOK_MODULES = {
    "pre_call",
    "main_identity",
    "log_write",
    "turn_start",
    "turn_end",
    "subagent_stop",
    "session_read_reminder",
}


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _string_set(name: str, path: Path = COMMON) -> set[str]:
    """The string literals inside ``const <name> = new Set([...])``."""
    match = re.search(rf"const {name} = new Set\(\[(.*?)\]\)", _text(path), re.DOTALL)
    assert match, f"{path.name} must declare a `{name}` set"
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def _imports(path: Path) -> list[tuple[str, str]]:
    """``(type-only marker, module)`` for every import statement, each on one line."""
    source = _text(path)
    lines = [line for line in source.splitlines() if line.startswith("import ")]
    for line in lines:
        assert " from " in line, f"{path.name}: keep each import on one line: {line!r}"
    return re.findall(r'^import (type )?[^\n]*? from "([^"]+)"', source, re.MULTILINE)


def test_the_plugins_ship_inside_the_package() -> None:
    assert SHIM.is_file(), f"the registered shim path does not exist: {SHIM}"
    assert SHIM.name == "plugin.ts"
    for path in (COMMON, SERVER, TYPES):
        assert path.is_file(), f"missing {path}"


def test_the_v2_directory_resolves_its_entrypoint_without_a_manifest() -> None:
    """The v2 directory ships no `package.json`. OpenCode 2 resolves the
    directory's entrypoint by trying `<dir>/server` with the `.ts` extension
    appended, so `server.ts` is found without one."""
    assert not (V2 / "package.json").exists()


def test_attribution_tool_names_match_the_canonical_list() -> None:
    """One canonical tool list, one renderer per harness wire form. A tool that
    starts consuming ``subagent_session_id`` is added to ``ATTRIBUTION_TOOL_IDS``
    and this fails until the literal list follows."""
    assert _string_set("ATTRIBUTION_TOOLS") == {
        opencode_tool_name(tool_id) for tool_id in ATTRIBUTION_TOOL_IDS
    }


def test_identity_tool_names_match_the_canonical_list() -> None:
    assert _string_set("IDENTITY_TOOLS") == {
        opencode_tool_name(tool_id) for tool_id in SESSION_IDENTITY_TOOL_IDS
    }


def test_the_two_families_are_disjoint() -> None:
    """They pick different injected parameter names, so a tool in both would be
    stamped twice with contradictory meanings."""
    assert not _string_set("ATTRIBUTION_TOOLS") & _string_set("IDENTITY_TOOLS")


def test_file_tools_cover_both_log_write_arms() -> None:
    """OpenCode 1's tool registry makes `write`/`edit` and `apply_patch` mutually
    exclusive by model id, so its shim must carry both arms or `log_write`
    silently misses every write on half the models. OpenCode 2's file tools
    are `write`, `edit` and `patch`. Each plugin reads its own major's set."""
    assert _string_set("FILE_TOOLS_V1") == {"write", "edit", "apply_patch"}
    assert _string_set("FILE_TOOLS_V2") == {"write", "edit", "patch"}
    assert "const FILE_TOOLS = FILE_TOOLS_V1" in _text(SHIM)
    assert "FILE_TOOLS_V2.has(tool)" in _text(SERVER)


def test_the_v1_shim_implements_exactly_its_four_hooks() -> None:
    hooks = re.findall(r'^    ("?[a-z.]+"?): async', _text(SHIM), re.MULTILINE)
    assert sorted(hook.strip('"') for hook in hooks) == sorted(
        ["event", "chat.message", "tool.execute.before", "tool.execute.after"]
    )


def test_the_v2_plugin_registers_its_hooks_and_the_subscription() -> None:
    source = _text(SERVER)
    registered = re.findall(r'ctx\.(tool|session)\.hook\("([a-z.]+)"', source)
    assert sorted(registered) == sorted(
        [
            ("tool", "execute.before"),
            ("tool", "execute.after"),
            ("session", "prompt"),
            ("session", "context"),
        ]
    )
    assert "ctx.event.subscribe({ signal })" in source


def test_every_mapped_hook_module_is_spawned() -> None:
    """The D12 mapping, module by module, in each plugin."""
    for path in (SHIM, SERVER):
        modules = set(re.findall(r'runHook\(python, "([a-z_]+)"', _text(path)))
        assert modules == HOOK_MODULES, f"{path.name} spawns {sorted(modules)}"


def test_hook_modules_are_invoked_with_the_opencode_harness() -> None:
    assert '"-P", "-m", `openphysics.hooks.${moduleName}`, "--harness", "opencode"' in _text(COMMON)


def test_turn_liveness_keys_on_session_status_not_session_idle() -> None:
    """OpenCode 1: `session.idle` is marked deprecated in the schema and
    published as a strict subset of `session.status`."""
    source = _text(SHIM)
    assert '"session.status"' in source
    assert '"session.idle"' not in source


def test_the_v2_plugin_keys_turns_on_the_execution_events() -> None:
    """The plugin ends a turn on a run's terminal execution event, and an
    interrupt ends one only when its reason is `user` or `inactivity`."""
    source = _text(SERVER)
    for event in (
        "session.execution.succeeded",
        "session.execution.failed",
        "session.execution.interrupted",
        "session.created",
        "session.deleted",
        "session.moved",
    ):
        assert f'"{event}"' in source, f"the v2 plugin does not handle {event}"
    assert _string_set("TURN_ENDING_INTERRUPTS", SERVER) == {"user", "inactivity"}
    for v1_only in ('"session.status"', '"chat.message"', "worktree"):
        assert v1_only not in source


def test_the_shim_mutates_rather_than_reassigns() -> None:
    """OpenCode 1 hands one shared output object to every hook and ignores what a
    hook returns, so a reassignment is dropped. Both mutation sites are the
    whole delivery mechanism for their signals."""
    source = _text(SHIM)
    assert "parts.push({" in source
    assert re.search(r"\(args as Record<string, unknown>\)\[key\] = value", source)
    assert not re.search(r"out(put)?\.(args|parts) =", source)


def test_the_v2_plugin_stamps_in_place_and_leaves_the_prompt_alone() -> None:
    """The stamp lands key by key on the tool event's own `input`; a call that
    carried no input gets the answer assigned as its input, since OpenCode 2
    runs the tool on the event's `input` after the hook. The reminder is pushed
    onto the `context` hook's `system` parts and never written into the prompt,
    whose edits become the user's persisted words."""
    source = _text(SERVER)
    assert "input[key] = value" in source
    assert 'e.system.push({ type: "text", text })' in source
    assert not re.search(r"\be\.(system|prompt) =", source)
    assert not re.search(r"prompt\.text\s*(\+)?=", source)


def test_the_pushed_reminder_part_carries_the_full_shape_and_a_marker() -> None:
    """A hook-pushed part bypasses the caller's `assign` step: without every
    field it is rejected before save. The marker is what tells it from OpenCode's
    own synthetic parts."""
    match = re.search(r"parts\.push\(\{(.*?)\}\)", _text(SHIM), re.DOTALL)
    assert match
    body = match.group(1)
    for field in ("id:", "sessionID,", "messageID,", 'type: "text"', "text,", "synthetic: true"):
        assert field in body, f"the pushed part is missing {field!r}"
    assert "metadata: { openphysics: REMINDER_MARKER }" in body


def test_the_shim_exports_exactly_one_plugin() -> None:
    """OpenCode 1's legacy-plugin loader walks every export of the entry module
    and throws ``Plugin export is not a function`` on anything that is not one,
    so a stray exported constant would take the whole plugin down. The shared
    helpers come in through the one relative import of ``./common.ts``, which
    the loader does not walk, and which exports no plugin of its own."""
    exports = re.findall(r"^export (?!type )(\S+) (\S+)", _text(SHIM), re.MULTILINE)
    assert exports == [("const", "OpenPhysicsPlugin:")]
    relative = [module for _, module in _imports(SHIM) if module.startswith(".")]
    assert relative == ["./common.ts"]
    common = _text(COMMON)
    assert "export default" not in common
    assert not re.search(r"^export const \w*Plugin\b", common, re.MULTILINE)


def test_the_v2_plugin_default_exports_its_definition_only() -> None:
    """OpenCode 2 decodes the module against `{ default: { id, setup } }`; a
    second plugin with the same id would fail activation."""
    source = _text(SERVER)
    assert re.findall(r"^export .*$", source, re.MULTILINE) == [
        'export default { id: "openphysics", setup }'
    ]


def test_the_shim_imports_only_what_the_runtime_provides() -> None:
    """No build step and no ``node_modules`` beside the installed package: a
    value import of anything but a Node builtin or the sibling ``common.ts``
    would fail at load. The ``@opencode-ai/plugin`` import is type-only and
    erased. Relative imports carry the ``.ts`` extension, which Node's type
    stripping and Bun both resolve."""
    for is_type, module in _imports(SHIM):
        assert is_type or module.startswith("node:") or module == "./common.ts", (
            f"value import of {module!r} is not available to the shim"
        )
    for _, module in _imports(COMMON):
        assert module.startswith("node:"), f"common.ts imports {module!r}"


def test_the_v2_plugin_imports_only_node_common_and_types() -> None:
    for is_type, module in _imports(SERVER):
        if is_type:
            assert module == "./types.ts", f"type import from {module!r}"
            continue
        assert module.startswith("node:") or module == "../common.ts", (
            f"value import of {module!r} is not available to the v2 plugin"
        )
    assert ("type ", "./types.ts") in _imports(SERVER)
    assert _imports(TYPES) == []
    assert "@opencode/plugin" not in _text(SERVER)
    assert "worktree" not in _text(TYPES)


def test_the_v1_shim_reports_every_warning_through_its_reporting_function() -> None:
    """OpenCode 1 draws the plugin process's stderr into its terminal
    interface, so ``plugin.ts`` reports through the function that writes to
    OpenCode's log: every ``runHook`` call passes it, and nothing in the file
    writes to stderr itself."""
    text = _text(SHIM)
    calls = re.findall(r"runHook\(([^()]*)\)", text)
    assert len(calls) == 7, calls
    assert all(call.rstrip().endswith(", report") for call in calls), calls
    assert "warn(" not in text
    assert "process.stderr" not in text
