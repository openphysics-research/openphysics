"""The keys the OpenCode 2 implementation owns in ``.opencode/opencode.json``.

``mcp.servers.openphysics`` with Code Mode off and an execution budget, and one
``plugins`` entry ``{package, options}`` naming the plugin directory inside the
installed package, written by the shared key-scoped writer: every user key and
plugin entry survives, the OpenCode 1 form's OpenPhysics entries are removed,
and a JSONC file is edited in place — or, where the editor refuses it, left
with the edits to make by hand.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from openphysics.providers.opencode import hooks_settings as v1_hooks
from openphysics.providers.opencode.config import (
    DEFAULT_MCP_TIMEOUT_MS,
    MANUAL_EDIT_OPENING,
    MCP_SERVER_KEY,
    OpenCodeConfigNeedsManualEditError,
    OpenCodeOwnedKeyShapeError,
    OPENPHYSICS_INSTRUCTIONS_PREFIX,
    rendered_major,
)
from openphysics.providers.opencode.v2 import config as v2_config
from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks


pytestmark = pytest.mark.opencode_major(2)

_COMMAND = ["/usr/bin/python3", "-m", "openphysics.mcp.server", "--project-root", "/p"]
_OLD_V2_DIR = "file:///opt/old/openphysics/hooks/_shim/opencode/v2"


def _write(project: Path) -> tuple[Path, str]:
    return v2_config.write_opencode_config(
        project,
        mcp_entry=v2_config.openphysics_mcp_entry(command=list(_COMMAND)),
        plugin_target=v2_hooks.plugin_spec(python="/usr/bin/python3"),
    )


def _config(project: Path) -> dict:
    return json.loads((project / ".opencode" / "opencode.json").read_text(encoding="utf-8"))


def _verdict_of(entries: list, package: str) -> v2_config.PluginsVerdict:
    """What ``entries`` of one layer do to the plugin ``package`` names."""
    return v2_config.plugins_verdict(
        v2_config.layered_plugins_entries({"plugins": entries}, None), package
    )


def _registered_of(entries: list, package: str) -> bool:
    verdict = _verdict_of(entries, package)
    return verdict.entry is not None and not verdict.disabled


def _removal_of(entries: list, package: str) -> str | None:
    removal = _verdict_of(entries, package).removal
    return removal.entry if removal is not None else None


def _registered(config: dict, spec: dict) -> bool:
    return _registered_of(v2_config.plugins_values(config), spec["package"])


def _removal(config: dict, spec: dict) -> str | None:
    return _removal_of(v2_config.plugins_values(config), spec["package"])


def _seed(project: Path, config: dict | str) -> Path:
    path = project / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(config if isinstance(config, str) else json.dumps(config), encoding="utf-8")
    return path


def test_the_server_entry_is_local_with_code_mode_off_and_an_execution_budget() -> None:
    entry = v2_config.openphysics_mcp_entry(command=list(_COMMAND))
    assert entry == {
        "type": "local",
        "command": _COMMAND,
        "disabled": False,
        "codemode": False,
        "timeout": {
            "startup": 30_000,
            "catalog": 30_000,
            "execution": DEFAULT_MCP_TIMEOUT_MS,
        },
    }
    assert "enabled" not in entry


def test_the_plugin_entry_names_the_packaged_directory() -> None:
    spec = v2_hooks.plugin_spec(python="/usr/bin/python3")
    assert spec == {
        "package": v2_hooks.packaged_plugin_dir().as_uri(),
        "options": {"python": "/usr/bin/python3"},
    }
    assert (v2_hooks.packaged_plugin_dir() / "server.ts").is_file()


def test_the_write_lands_the_two_owned_keys(tmp_path: Path) -> None:
    _write(tmp_path)
    written = _config(tmp_path)
    assert written["mcp"]["servers"][MCP_SERVER_KEY]["codemode"] is False
    assert written["plugins"] == [v2_hooks.plugin_spec(python="/usr/bin/python3")]
    assert "plugin" not in written
    assert rendered_major(written) == 2


def test_user_entries_survive_and_ours_lands_once(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        {
            "theme": "dark",
            "mcp": {"servers": {"theirs": {"type": "remote", "url": "https://x"}}},
            "plugins": [
                "their-plugin",
                {"package": "@acme/opencode-plugin", "options": {"strict": True}},
                "-acme.reviewer",
            ],
        },
    )
    _write(tmp_path)
    written = _config(tmp_path)
    assert written["theme"] == "dark"
    assert written["mcp"]["servers"]["theirs"] == {"type": "remote", "url": "https://x"}
    assert written["plugins"] == [
        "their-plugin",
        {"package": "@acme/opencode-plugin", "options": {"strict": True}},
        "-acme.reviewer",
        v2_hooks.plugin_spec(python="/usr/bin/python3"),
    ]


def test_a_moved_install_s_entry_is_replaced_in_place(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        {"plugins": ["first", {"package": _OLD_V2_DIR, "options": {}}, "last", _OLD_V2_DIR]},
    )
    _write(tmp_path)
    assert _config(tmp_path)["plugins"] == [
        "first",
        v2_hooks.plugin_spec(python="/usr/bin/python3"),
        "last",
    ]


def test_the_opencode_1_entries_are_stripped(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        {
            "mcp": {
                MCP_SERVER_KEY: {"type": "local", "command": list(_COMMAND), "enabled": True},
                "theirs": {"type": "local", "command": ["x"]},
            },
            "plugin": [v1_hooks.plugin_spec(), "their-v1-plugin"],
        },
    )
    _write(tmp_path)
    written = _config(tmp_path)
    assert MCP_SERVER_KEY not in {k for k in written["mcp"] if k != "servers"}
    assert written["mcp"]["theirs"] == {"type": "local", "command": ["x"]}
    assert written["plugin"] == ["their-v1-plugin"]
    assert rendered_major(written) == 2


def test_the_write_is_idempotent(tmp_path: Path) -> None:
    path, first = _write(tmp_path)
    before = path.read_bytes()
    _, second = _write(tmp_path)
    assert first == second
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("entry", "package"),
    [
        ("their-plugin", "their-plugin"),
        ({"package": "@acme/p", "options": {"a": 1}}, "@acme/p"),
        ("-openphysics", None),
        ({"options": {}}, None),
        (3, None),
    ],
)
def test_the_entry_reader_takes_both_forms_and_no_removal(entry, package) -> None:
    assert v2_config.plugins_entry_package(entry) == package


def test_a_removal_after_our_entry_reads_as_no_entry() -> None:
    spec = v2_hooks.plugin_spec()
    assert _registered({"plugins": [spec]}, spec)
    assert not _registered({"plugins": [spec, "-openphysics"]}, spec)
    assert not _registered({"plugins": [spec, "-*"]}, spec)
    # A ``<prefix>.*`` wildcard selects ids starting with ``<prefix>.``, which
    # the dot-free ``openphysics`` never does.
    assert _registered({"plugins": [spec, "-openph.*"]}, spec)
    assert _registered({"plugins": ["-openphysics", spec]}, spec)
    assert _registered({"plugins": [spec, "-acme.reviewer"]}, spec)


def test_a_stale_entry_is_one_naming_another_install_s_directory() -> None:
    spec = v2_hooks.plugin_spec()
    assert v2_config.stale_plugin_entry({"plugins": [_OLD_V2_DIR]}, spec) == _OLD_V2_DIR
    assert v2_config.stale_plugin_entry({"plugins": [spec]}, spec) is None
    assert v2_config.stale_plugin_entry({"plugins": ["their-plugin"]}, spec) is None


@pytest.mark.parametrize(
    "malformed",
    [
        {"mcp": []},
        {"mcp": {"servers": "x"}},
        {"mcp": {"servers": {MCP_SERVER_KEY: "x"}}},
        {"plugins": {}},
    ],
)
def test_a_malformed_owned_key_is_skipped_by_the_readers_and_refused_by_the_upsert(
    tmp_path: Path, malformed: dict
) -> None:
    spec = v2_hooks.plugin_spec()
    assert _registered(malformed, spec) is False
    assert v2_config.stale_plugin_entry(malformed, spec) is None
    assert v2_config.openphysics_entry_of(malformed) is None
    assert rendered_major(malformed) is None
    path = _seed(tmp_path, malformed)
    with pytest.raises(OpenCodeOwnedKeyShapeError):
        _write(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == malformed


def _refused(config: dict) -> str:
    """A JSONC file holding ``config`` whose ``mcp`` key appears twice — a
    duplicate key on an edited path, which the editor refuses."""
    body = json.dumps({"mcp": {}, **config})
    return '// mine\n{"mcp": "shadowed", ' + body[1:] + "\n"


@pytest.mark.parametrize("instructions", ["docs/only.md", [], None])
def test_an_instructions_value_holding_none_of_ours_is_left_as_it_is(
    instructions: object,
) -> None:
    """The OpenCode 2 merge, as the OpenCode 1 one: a user's bare string stays
    a string, and an empty list and a ``null`` stay."""
    config = {"instructions": instructions}
    before = copy.deepcopy(config)
    updated = v2_config.apply_openphysics_keys(
        config,
        mcp_entry=v2_config.openphysics_mcp_entry(command=list(_COMMAND)),
        plugin_target=v2_hooks.plugin_spec(python="/usr/bin/python3"),
    )
    assert updated["instructions"] == instructions
    assert type(updated["instructions"]) is type(instructions)
    assert config == before
    ours = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    assert "instructions" not in v2_config.apply_openphysics_keys(
        {"instructions": ours},
        mcp_entry=v2_config.openphysics_mcp_entry(command=list(_COMMAND)),
        plugin_target=v2_hooks.plugin_spec(python="/usr/bin/python3"),
    )


_OURS = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"


@pytest.mark.parametrize(
    ("instructions", "kept"),
    [
        (["docs/a.md", _OURS, "docs/b.md"], ["docs/a.md", "docs/b.md"]),
        ([_OURS, "docs/a.md", _OURS], ["docs/a.md"]),
        ([_OURS], None),
        (_OURS, None),
    ],
    ids=["between", "twice", "only", "string"],
)
def test_the_merge_takes_our_instructions_entries_out_of_a_copy(
    instructions: object, kept: object
) -> None:
    """The OpenCode 2 merge, as the OpenCode 1 one: a new configuration, and
    the one it was given as it was."""
    config = {
        "instructions": instructions,
        "mcp": {"servers": {"theirs": {"type": "local", "command": ["their-binary"]}}},
        "plugins": ["their-plugin"],
    }
    before = copy.deepcopy(config)
    updated = v2_config.apply_openphysics_keys(
        config,
        mcp_entry=v2_config.openphysics_mcp_entry(command=list(_COMMAND)),
        plugin_target=v2_hooks.plugin_spec(python="/usr/bin/python3"),
    )
    assert updated.get("instructions") == kept
    assert config == before


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_a_null_instructions_is_left_as_it_is(tmp_path: Path, jsonc: bool) -> None:
    path = _seed(tmp_path, ("// mine\n" if jsonc else "") + '{"instructions": null}\n')
    _write(tmp_path)
    written = v2_config.read_opencode_config(path)
    assert "instructions" in written and written["instructions"] is None
    assert MCP_SERVER_KEY in written["mcp"]["servers"]
    if jsonc:
        assert path.read_text(encoding="utf-8").startswith('// mine\n{"instructions": null, ')


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_a_configuration_that_cannot_be_encoded_is_a_refusal_not_a_raise(
    tmp_path: Path, jsonc: bool
) -> None:
    """A ``\\ud800`` escape decodes to a lone surrogate, which the merge moves
    into the ``plugins`` list: the write is refused with the hand edits, the
    dry run agrees, and neither the writer nor the compose raises."""
    from openphysics.adapters import regenerate
    from openphysics.project import DEFAULT_CONFIG
    from openphysics.providers.opencode.config import can_rewrite

    text = ("// mine\n" if jsonc else "") + '{"plugins": "\\ud800"}\n'
    path = _seed(tmp_path, text)
    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    assert str(excinfo.value).startswith(MANUAL_EDIT_OPENING.format(path=path))
    assert not can_rewrite(
        path,
        transform=lambda data: v2_config.apply_openphysics_keys(
            data,
            mcp_entry=v2_config.openphysics_mcp_entry(command=list(_COMMAND)),
            plugin_target=v2_hooks.plugin_spec(python="/usr/bin/python3"),
        ),
    )
    assert path.read_text(encoding="utf-8") == text

    staff = [m for m in DEFAULT_CONFIG["staff"] if m.get("slot") == "main"]
    result = regenerate(
        tmp_path,
        staff=staff,
        capabilities=DEFAULT_CONFIG["capabilities"],
        harnesses=("opencode",),
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    note = target.compatibility_notes[0]
    assert note.startswith(MANUAL_EDIT_OPENING.format(path=path))
    assert f'set "{MCP_SERVER_KEY}" under "mcp.servers"' in note
    assert path.read_text(encoding="utf-8") == text


def test_a_jsonc_file_is_edited_in_place(tmp_path: Path) -> None:
    path = _seed(tmp_path, '// mine\n{"plugins": ["their-plugin",],}\n')
    _write(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith('// mine\n{"plugins": ["their-plugin", ')
    written = v2_config.read_opencode_config(path)
    assert written["plugins"] == [
        "their-plugin",
        v2_hooks.plugin_spec(python="/usr/bin/python3"),
    ]
    assert written["mcp"]["servers"][MCP_SERVER_KEY]["command"] == _COMMAND


def test_the_hand_edit_names_the_opencode_2_keys(tmp_path: Path) -> None:
    path = _seed(tmp_path, _refused({"plugins": ["their-plugin"]}))
    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)
    assert message.startswith(MANUAL_EDIT_OPENING.format(path=path) + " Make these ")
    assert message.startswith(
        f"OpenPhysics could not update its own entries in {path}, so the "
        "OpenPhysics keys were not written. Make these "
    )
    assert f'set "{MCP_SERVER_KEY}" under "mcp.servers"' in message
    assert 'to "plugins"' in message
    assert "Make these 2 edits by hand" in message
    assert "other OpenCode form" not in message


def test_the_hand_edit_names_the_opencode_1_entries_to_remove(tmp_path: Path) -> None:
    shim = v1_hooks.plugin_spec()
    _seed(
        tmp_path,
        _refused(
            {
                "mcp": {MCP_SERVER_KEY: {"type": "local", "command": list(_COMMAND)}},
                "plugin": [shim],
            }
        ),
    )
    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)
    assert "Make these 3 edits by hand" in message
    assert (
        "Remove the OpenPhysics entries of the other OpenCode form: "
        f'mcp.{MCP_SERVER_KEY}, the entry "{shim[0]}" of "plugin".'
    ) in message


def test_the_hand_edit_names_an_instructions_entry_of_ours_once(tmp_path: Path) -> None:
    """Beside the OpenCode 1 entries, our ``instructions`` entry is the
    writer's own removal, and the other form's line does not repeat it."""
    shim = v1_hooks.plugin_spec()
    stale = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    _seed(
        tmp_path,
        _refused(
            {
                "mcp": {MCP_SERVER_KEY: {"type": "local", "command": list(_COMMAND)}},
                "plugin": [shim],
                "instructions": [stale, "docs/house-style.md"],
            }
        ),
    )
    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)
    assert "Make these 4 edits by hand" in message
    assert message.count(json.dumps(stale)) == 1
    assert f'remove {json.dumps(stale)} from "instructions"' in message
    assert (
        "Remove the OpenPhysics entries of the other OpenCode form: "
        f'mcp.{MCP_SERVER_KEY}, the entry "{shim[0]}" of "plugin".'
    ) in message


@pytest.mark.parametrize(
    ("package", "ours"),
    [
        ("file:///opt/a/openphysics/hooks/_shim/opencode/v2", True),
        ("file:///opt/a/openphysics/hooks/_shim/opencode/v2/", True),
        ("_shim/opencode/v2", True),
        ("file:///home/u/my_shim/opencode/v2", False),
        ("file:///home/u/not_shim/opencode/v2/", False),
    ],
)
def test_the_opencode_2_tail_starts_at_a_path_segment(package: str, ours: bool) -> None:
    assert v2_config.is_openphysics_v2_plugin_entry(package) is ours
    assert v2_config.is_openphysics_v2_plugin_entry({"package": package}) is ours


@pytest.mark.parametrize(
    ("after", "registered"),
    [
        (["-openphysics", "openphysics"], True),
        (["-openphysics", "*"], True),
        (["-openphysics", "openph.*"], False),
        (["-openphysics"], False),
        (["-*", "openphysics", "-openphysics"], False),
        (["openphysics"], True),
        (["-openphysics", {"package": "openphysics"}], True),
        (["-openphysics", {"package": "*", "options": {}}], True),
        (["-openphysics", {"package": "openph.*"}], False),
    ],
)
def test_a_later_selector_entry_re_enables_the_plugin(after: list, registered: bool) -> None:
    """``plugin/supervisor.ts``: a non-removal entry that selects a loaded
    plugin's id — the id, ``*``, or a matching ``<prefix>.*`` — enables it
    again after a removal."""
    spec = v2_hooks.plugin_spec()
    assert _registered({"plugins": [spec, *after]}, spec) is registered


def test_a_selector_before_our_entry_loads_nothing() -> None:
    spec = v2_hooks.plugin_spec()
    assert _registered_of(["openphysics"], spec["package"]) is False


def test_the_plugin_id_is_the_one_server_ts_declares() -> None:
    import re

    source = (v2_hooks.packaged_plugin_dir() / "server.ts").read_text(encoding="utf-8")
    declared = re.findall(
        r"""^export default \{\s*id:\s*["']([^"']+)["']""", source, re.MULTILINE
    )
    assert declared == [v2_config.PLUGIN_ID]


# --- the removal that disables our entry -------------------------------------


@pytest.mark.parametrize(
    ("after", "removal"),
    [
        ([], None),
        (["-openphysics"], "-openphysics"),
        (["-*"], "-*"),
        (["-openph.*"], None),
        (["-acme.reviewer"], None),
        (["-openphysics", "openphysics"], None),
        (["-openphysics", {"package": "*", "options": {}}], None),
        (["-openphysics", "openph.*"], "-openphysics"),
        (["-openphysics", "-*"], "-*"),
        (["-*", "openphysics", "-openphysics"], "-openphysics"),
    ],
)
def test_the_removal_that_disables_our_entry_is_named(after: list, removal) -> None:
    """The last removal after the last entry that enables the plugin, as
    written; none when a later entry re-enables it."""
    spec = v2_hooks.plugin_spec()
    config = {"plugins": [spec, *after]}
    assert _removal(config, spec) == removal
    assert (removal is None) == _registered(config, spec)


def test_a_removal_before_our_entry_or_without_it_disables_nothing() -> None:
    spec = v2_hooks.plugin_spec()
    assert _removal({"plugins": ["-openphysics", spec]}, spec) is None
    assert _removal({"plugins": ["-openphysics"]}, spec) is None
    assert _removal({"plugins": {}}, spec) is None


# --- the shape refusals' wording ---------------------------------------------


@pytest.mark.parametrize(
    ("malformed", "message"),
    [
        (
            {"mcp": {"servers": "x"}},
            "mcp.servers holds a str, not an object; the OpenPhysics keys were "
            "not written.",
        ),
        (
            {"mcp": {"servers": {MCP_SERVER_KEY: "x"}}},
            "mcp.servers.openphysics holds a str, not a server object; the "
            "OpenPhysics keys were not written.",
        ),
        (
            {"plugins": {}},
            "plugins holds a dict, not a list; the OpenPhysics keys were not "
            "written.",
        ),
    ],
)
def test_the_shape_refusals_read_as_approved(
    tmp_path: Path, malformed: dict, message: str
) -> None:
    _seed(tmp_path, malformed)
    with pytest.raises(OpenCodeOwnedKeyShapeError) as excinfo:
        _write(tmp_path)
    assert str(excinfo.value) == message


def test_configure_keeps_a_removal_that_disables_our_entry(tmp_path: Path) -> None:
    """The writer leaves a user's removal where it is, so the removal still
    disables the entry it rewrote: the plugin row's remedy is a hand edit."""
    spec = v2_hooks.plugin_spec(python="/usr/bin/python3")
    _seed(tmp_path, {"plugins": [spec, "-openphysics"]})
    _write(tmp_path)
    written = _config(tmp_path)
    assert written["plugins"] == [spec, "-openphysics"]
    assert _removal(written, spec) == "-openphysics"
    assert not _registered(written, spec)


def test_the_removal_detector_agrees_with_the_registration_reader() -> None:
    """Over every ``plugins`` array up to four entries from a small alphabet,
    a removal is named exactly when our entry is present and not registered.
    The alphabet holds our entry in both forms, another install's entry,
    removals that select our id and ones that do not, re-enabling entries,
    and a ``{package}`` object whose package starts with ``-`` (an add, never
    a removal)."""
    import itertools

    spec = v2_hooks.plugin_spec()
    package = spec["package"]
    alphabet = [
        package,
        spec,
        _OLD_V2_DIR,
        "-openphysics",
        "-*",
        "-foo.*",
        "-other",
        "openphysics",
        "*",
        {"package": "-openphysics"},
    ]
    checked = 0
    for length in range(5):
        for entries in itertools.product(alphabet, repeat=length):
            entries = list(entries)
            removal = _removal_of(entries, package)
            present = any(v2_config.plugins_entry_package(e) == package for e in entries)
            registered = _registered_of(entries, package)
            if present and not registered:
                assert removal is not None, entries
                assert removal in entries, entries
                assert v2_config.selector_selects_openphysics(
                    v2_config.plugins_removal_selector(removal) or ""
                ), entries
            else:
                assert removal is None, entries
            checked += 1
    assert checked == sum(len(alphabet) ** n for n in range(5))


def test_the_layered_entries_read_opencode_json_then_the_sibling() -> None:
    """A bare string counts as one entry; a sibling that is not an object —
    one that could not be read or parsed is ``None`` — contributes none."""
    spec = v2_hooks.plugin_spec()
    layered = v2_config.layered_plugins_entries({"plugins": [spec]}, {"plugins": "-openphysics"})
    assert layered == [
        (v2_config.CONFIG_LAYER, spec),
        (v2_config.SIBLING_LAYER, "-openphysics"),
    ]
    for sibling in (None, [], "text", {"plugins": {}}):
        assert v2_config.layered_plugins_entries({"plugins": [spec]}, sibling) == [
            (v2_config.CONFIG_LAYER, spec)
        ]


@pytest.mark.parametrize(
    ("config_entries", "sibling_entries", "disabled", "layer"),
    [
        (["SPEC", "-openphysics"], ["openphysics"], False, None),
        (["SPEC"], ["-openphysics"], True, v2_config.SIBLING_LAYER),
        (["SPEC", "-*"], ["-openphysics"], True, v2_config.SIBLING_LAYER),
        (["SPEC", "-*"], [], True, v2_config.CONFIG_LAYER),
        (["-openphysics"], ["SPEC"], False, None),
    ],
)
def test_the_verdict_over_both_layers_names_the_deciding_removal_s_layer(
    config_entries: list, sibling_entries: list, disabled: bool, layer: str | None
) -> None:
    spec = v2_hooks.plugin_spec()
    swap = lambda entries: [spec if entry == "SPEC" else entry for entry in entries]  # noqa: E731
    verdict = v2_config.plugins_verdict(
        v2_config.layered_plugins_entries(
            {"plugins": swap(config_entries)}, {"plugins": swap(sibling_entries)}
        ),
        spec["package"],
    )
    assert verdict.entry == spec
    assert verdict.disabled is disabled
    assert (verdict.removal.layer if verdict.removal else None) == layer
