"""The three keys the OpenCode adapter owns in ``.opencode/opencode.json``.

OpenCode merges every config layer it finds, so the adapter never needs to own
a whole file: it owns ``mcp.openphysics``, one ``instructions`` entry, and one
``plugin`` entry, and writes them with a key-scoped read-modify-write. Two
properties matter and are easy to lose:

- a user key in that same file survives the write, and so does a foreign MCP
  server beside ours;
- the sibling ``opencode.jsonc``, which merges *after* the ``.json`` and can
  override scalars we wrote, is never written.

A file that exists but does not parse is left alone rather than overwritten:
the alternative silently discards the user's own keys. A file that parses only
because OpenCode reads JSONC — comments, trailing commas — is edited in place,
so only OpenPhysics's own entries change; where that cannot be confined to them,
it is left alone with the edits to make by hand.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.providers.opencode.adapter import _MANUAL_EDIT_NOTE, _REPAIR_NOTE
from openphysics.providers.opencode.config import (
    DEFAULT_MCP_TIMEOUT_MS,
    JSONC_COMMENTS,
    JSONC_TRAILING_COMMAS,
    MANUAL_EDIT_OPENING,
    MCP_SERVER_KEY,
    OpenCodeConfigError,
    OpenCodeConfigNeedsManualEditError,
    OpenCodeOwnedKeyShapeError,
    OPENPHYSICS_INSTRUCTIONS_PREFIX,
    UnterminatedCommentError,
    apply_openphysics_keys,
    openphysics_mcp_entry,
    read_opencode_config,
    read_opencode_config_source,
    strip_jsonc,
    write_opencode_config,
)
from openphysics.providers.opencode_paths import (
    project_opencode_config_jsonc_path,
)
from openphysics.providers.opencode.hooks_settings import (
    packaged_shim_path,
    plugin_spec,
)


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return [m for m in config["staff"] if m.get("slot") == "main"], config["capabilities"]


def _config(project: Path) -> dict:
    return json.loads((project / ".opencode" / "opencode.json").read_text(encoding="utf-8"))


def _write(project: Path, **kwargs) -> tuple[Path, str]:
    return write_opencode_config(
        project,
        mcp_entry=openphysics_mcp_entry(command=["/usr/bin/python3", "-m", "x"]),
        plugin_target="file:///opt/openphysics/plugin.ts",
        **kwargs,
    )


# --- the entry the render path writes --------------------------------------


def test_mcp_entry_is_local_with_project_root_and_an_explicit_timeout(
    tmp_path: Path,
) -> None:
    """The timeout is the only control OpenPhysics has over the per-call budget:
    OpenCode's 30 s default covers connect and listTools only, and an unset
    ``timeout`` leaves each call to the MCP SDK's own default."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    entry = _config(tmp_path)["mcp"]["openphysics"]
    assert entry["type"] == "local"
    assert entry["enabled"] is True
    assert entry["timeout"] == DEFAULT_MCP_TIMEOUT_MS
    assert "--project-root" in entry["command"]
    assert str(tmp_path.resolve()) in entry["command"]
    # One array, interpreter first — OpenCode's local-MCP schema has no
    # command/args split.
    assert entry["command"][0].endswith("python") or "python" in entry["command"][0]


def test_plugin_entry_points_at_the_packaged_shim(tmp_path: Path) -> None:
    """The registration names the shim inside the installed package, so the
    project carries no OpenPhysics JavaScript, and carries the interpreter the
    shim spawns the hook modules with in its options."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    plugins = _config(tmp_path)["plugin"]
    assert plugins == [plugin_spec()]
    spec, options = plugins[0]
    assert spec.startswith("file://")
    assert options["python"] == sys.executable
    shim = packaged_shim_path()
    assert shim.is_absolute()
    # Inside the installed package, not in the project.
    assert "openphysics/hooks" in shim.as_posix()
    assert not str(shim).startswith(str(tmp_path))


def test_the_owned_keys_are_the_mcp_server_and_the_plugin(tmp_path: Path) -> None:
    """Root guidance is a managed block in the root guidance file, not an
    ``instructions`` entry, so the writer leaves that key out entirely."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    assert sorted(_config(tmp_path)) == ["mcp", "plugin"]


def test_an_instructions_entry_from_an_earlier_install_is_dropped(
    tmp_path: Path,
) -> None:
    """An entry under ``.openphysics/generated/opencode/`` is one OpenPhysics
    wrote. Left there it would load a second, stale copy of the same guidance —
    so writing the owned keys takes it out, and the user's own entries stay."""
    stale = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    updated = apply_openphysics_keys(
        {"instructions": ["docs/house-style.md", stale]},
        mcp_entry={"type": "local", "command": ["x"]},
        plugin_target="file:///p.ts",
    )
    assert updated["instructions"] == ["docs/house-style.md"]


def test_the_instructions_key_goes_when_only_our_entry_was_in_it() -> None:
    updated = apply_openphysics_keys(
        {"instructions": OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"},
        mcp_entry={"type": "local", "command": ["x"]},
        plugin_target="file:///p.ts",
    )
    assert "instructions" not in updated


def test_config_write_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    path = tmp_path / ".opencode" / "opencode.json"
    before = path.read_text(encoding="utf-8")
    check_idempotent(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert path.read_text(encoding="utf-8") == before


# --- key-scoped merge ------------------------------------------------------


def test_foreign_keys_and_foreign_mcp_servers_survive(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "theme": "opencode",
                "model": "openrouter/openai/gpt-5.6-luna",
                "mcp": {"their-server": {"type": "local", "command": ["their-binary"]}},
                "instructions": ["docs/house-style.md"],
                "plugin": ["their-plugin"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    _write(tmp_path)

    updated = json.loads(config_path.read_text(encoding="utf-8"))
    assert updated["$schema"] == "https://opencode.ai/config.json"
    assert updated["theme"] == "opencode"
    assert updated["model"] == "openrouter/openai/gpt-5.6-luna"
    assert updated["mcp"]["their-server"] == {
        "type": "local",
        "command": ["their-binary"],
    }
    assert updated["mcp"]["openphysics"]["type"] == "local"
    # Their array entries keep their order and ours is appended once.
    assert updated["instructions"] == ["docs/house-style.md"]
    assert updated["plugin"] == ["their-plugin", "file:///opt/openphysics/plugin.ts"]


def test_a_second_write_does_not_duplicate_the_array_entries(tmp_path: Path) -> None:
    _write(tmp_path)
    first = (tmp_path / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    _write(tmp_path)
    assert (tmp_path / ".opencode" / "opencode.json").read_text(encoding="utf-8") == first


@pytest.mark.parametrize("instructions", ["docs/only.md", [], None])
def test_an_instructions_value_holding_none_of_ours_is_left_as_it_is(
    instructions: object,
) -> None:
    """OpenCode's schema also accepts a bare string; a user who wrote one keeps
    it as they wrote it, and an empty list and a ``null`` stay: the writer
    changes only OpenPhysics's own entries."""
    config = {"instructions": instructions}
    before = copy.deepcopy(config)
    updated = apply_openphysics_keys(
        config,
        mcp_entry={"type": "local", "command": ["x"]},
        plugin_target="file:///p.ts",
    )
    assert updated["instructions"] == instructions
    assert type(updated["instructions"]) is type(instructions)
    assert config == before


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
    """The merge returns a new configuration and leaves the one it was given,
    which is the file's parse the writer still compares against, as it was."""
    config = {
        "instructions": instructions,
        "mcp": {"theirs": {"type": "local", "command": ["their-binary"]}},
        "plugin": ["their-plugin"],
    }
    before = copy.deepcopy(config)
    updated = apply_openphysics_keys(
        config,
        mcp_entry={"type": "local", "command": ["x"]},
        plugin_target="file:///p.ts",
    )
    assert updated.get("instructions") == kept
    assert config == before


def test_the_jsonc_sibling_is_never_written(tmp_path: Path) -> None:
    """It merges after the ``.json`` and can override scalars we wrote, so
    readiness reports it — but nothing edits it."""
    jsonc = tmp_path / ".opencode" / "opencode.jsonc"
    jsonc.parent.mkdir(parents=True)
    original = '// theirs\n{ "theme": "system" }\n'
    jsonc.write_text(original, encoding="utf-8")

    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert jsonc.read_text(encoding="utf-8") == original


def test_a_root_level_opencode_json_is_not_touched(tmp_path: Path) -> None:
    """The adapter writes one file, under ``.opencode/``. A user's own
    root-level config is a different layer and stays theirs."""
    root_config = tmp_path / "opencode.json"
    original = json.dumps({"theme": "system"}, indent=2) + "\n"
    root_config.write_text(original, encoding="utf-8")

    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert root_config.read_text(encoding="utf-8") == original
    assert (tmp_path / ".opencode" / "opencode.json").is_file()


# --- unparseable input is never clobbered ---------------------------------


def test_an_unparseable_config_is_left_alone(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    # Not JSONC: no parser reads this. A comment is a separate case below.
    broken = '{ "theme": "opencode"\n  "model" }\n'
    config_path.write_text(broken, encoding="utf-8")

    try:
        _write(tmp_path)
    except OpenCodeConfigError:
        pass
    else:  # pragma: no cover - the assertion below carries the failure
        raise AssertionError("expected OpenCodeConfigError")

    assert config_path.read_text(encoding="utf-8") == broken


def test_the_render_reports_an_unparseable_config_as_a_manual_target(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("not json at all\n", encoding="utf-8")

    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    assert target.visibility_status == "unsupported"
    assert target.setup_required is True
    assert config_path.read_text(encoding="utf-8") == "not json at all\n"
    # The rest of the render still landed.
    assert (tmp_path / ".opencode" / "agent").is_dir()


@pytest.mark.parametrize(
    "config",
    [
        {"mcp": "not-a-dict"},
        {"mcp": [{"their-server": {}}]},
        {"mcp": {"openphysics": "not-a-server-object"}},
        {"instructions": {"docs": "house-style.md"}},
        {"instructions": 42},
        {"plugin": 42},
        {"plugin": {"spec": "theirs"}},
    ],
)
def test_a_wrong_shaped_owned_key_is_refused_not_discarded(
    tmp_path: Path, config: dict
) -> None:
    """Replacing it would delete whatever the user meant by it, silently. The
    refusal routes into the same degradation path an unparseable file takes."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    original = json.dumps(config, indent=2) + "\n"
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(OpenCodeOwnedKeyShapeError) as excinfo:
        _write(tmp_path)

    assert config_path.read_text(encoding="utf-8") == original
    # The two causes degrade identically but are logged under different
    # events; the subclass is what tells them apart.
    assert excinfo.value.event == "config_owned_key_shape"
    assert isinstance(excinfo.value, OpenCodeConfigError)


def test_an_unparseable_file_and_a_wrong_shaped_key_log_different_events(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("{not json", encoding="utf-8")

    with pytest.raises(OpenCodeConfigError) as excinfo:
        _write(tmp_path)

    assert type(excinfo.value) is OpenCodeConfigError
    assert excinfo.value.event == "config_unparseable"
    assert OpenCodeOwnedKeyShapeError.event != OpenCodeConfigError.event


def test_the_render_reports_a_wrong_shaped_owned_key_as_a_manual_target(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    original = json.dumps({"instructions": 42}, indent=2) + "\n"
    config_path.write_text(original, encoding="utf-8")

    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    assert target.setup_required is True
    assert config_path.read_text(encoding="utf-8") == original


def test_a_tuple_form_plugin_entry_and_a_foreign_server_still_merge() -> None:
    """The shapes OpenCode's own schema allows are merged, not refused: a
    `[spec, options]` plugin entry and a user's own MCP server."""
    updated = apply_openphysics_keys(
        {
            "mcp": {"theirs": {"type": "local", "command": ["their-binary"]}},
            "plugin": [["their-plugin", {"option": 1}]],
            "instructions": "docs/only.md",
        },
        mcp_entry={"type": "local", "command": ["x"]},
        plugin_target="file:///p.ts",
    )
    assert updated["mcp"]["theirs"] == {"type": "local", "command": ["their-binary"]}
    assert updated["plugin"] == [["their-plugin", {"option": 1}], "file:///p.ts"]
    assert updated["instructions"] == "docs/only.md"


def test_an_empty_file_reads_as_an_empty_config(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("\n", encoding="utf-8")
    assert read_opencode_config(config_path) == {}
    _write(tmp_path)
    assert "openphysics" in json.loads(config_path.read_text(encoding="utf-8"))["mcp"]


def test_a_json_array_is_refused_rather_than_replaced(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("[1, 2, 3]\n", encoding="utf-8")
    try:
        read_opencode_config(config_path)
    except OpenCodeConfigError:
        return
    raise AssertionError("expected OpenCodeConfigError for a non-object config")



# --- JSONC: read what OpenCode reads, rewrite only what round-trips --------


# Verbatim from the pinned clone's own docs, ``anomalyco/opencode@ebece6e``
# ``packages/web/src/content/docs/config.mdx``: the format example at the top of
# the page (lines 14-22) and the agent example (lines 508-524). Both are
# labelled ``opencode.jsonc`` there, and OpenCode reads a ``.json`` with the same
# parser, so both are configs a user can legally have at
# ``.opencode/opencode.json``.
DOCS_FORMAT_EXAMPLE = """{
  "$schema": "https://opencode.ai/config.json",
  "model": "anthropic/claude-sonnet-4-5",
  "autoupdate": true,
  "server": {
    "port": 4096,
  },
}
"""

DOCS_AGENT_EXAMPLE = """{
  "$schema": "https://opencode.ai/config.json",
  "agent": {
    "code-reviewer": {
      "description": "Reviews code for best practices and potential issues",
      "model": "anthropic/claude-sonnet-4-5",
      "prompt": "You are a code reviewer. Focus on security, performance, and maintainability.",
      "tools": {
        // Disable file modification tools for review-only agent
        "write": false,
        "edit": false,
      },
    },
  },
}
"""


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('// leading\n{"a": 1}', {"a": 1}),
        ('{"a": 1} // trailing', {"a": 1}),
        ('{"a": 1}\n/* trailing block */\n', {"a": 1}),
        ('{ /* before the key */ "a": 1 }', {"a": 1}),
        ('{"a" /* before the colon */ : 1}', {"a": 1}),
        ('{"a": /* before the value */ 1}', {"a": 1}),
        ('{"a": 1 /* after the value */, "b": 2}', {"a": 1, "b": 2}),
        ('{"a": 1, // between members\n "b": 2}', {"a": 1, "b": 2}),
        ('{"a": [1, // inside an array\n 2]}', {"a": [1, 2]}),
        ('{"a": 1 /* a\nmultiline\ncomment */ }', {"a": 1}),
        ('{"a": 1, /* two */ /* in a row */ "b": 2}', {"a": 1, "b": 2}),
        ('{"a": 1}//', {"a": 1}),
        ('{"a": 1}/**/', {"a": 1}),
    ],
)
def test_a_comment_in_any_position_is_read_as_whitespace(
    source: str, expected: dict
) -> None:
    stripped, constructs = strip_jsonc(source)
    assert json.loads(stripped) == expected
    assert constructs == (JSONC_COMMENTS,)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('{"a": "// not a comment"}', {"a": "// not a comment"}),
        ('{"a": "/* not a comment */"}', {"a": "/* not a comment */"}),
        ('{"url": "https://example.com/a//b"}', {"url": "https://example.com/a//b"}),
        ('{"a": "a trailing comma, }"}', {"a": "a trailing comma, }"}),
        ('{"a": "an escaped quote \\" // still the string"}',
         {"a": 'an escaped quote " // still the string'}),
        ('{"a": "ends in a backslash \\\\", "b": 2}',
         {"a": "ends in a backslash \\", "b": 2}),
    ],
)
def test_a_comment_or_comma_inside_a_string_is_data(source: str, expected: dict) -> None:
    """The stripper's whole burden: ``//`` and ``,`` mean nothing inside a
    literal, and a backslash escapes whatever follows it — including the quote
    that would otherwise end the string."""
    stripped, constructs = strip_jsonc(source)
    assert json.loads(stripped) == expected
    assert constructs == ()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('{"a": 1,}', {"a": 1}),
        ('[1, 2,]', [1, 2]),
        ('{"a": {"b": [1,],},}', {"a": {"b": [1]}}),
        ('[[1,],[2,],]', [[1], [2]]),
        ('{"a": [1, /* then a comment */ ],}', {"a": [1]}),
        ('{"a": 1,\n\n   }', {"a": 1}),
    ],
)
def test_a_trailing_comma_at_any_depth_is_dropped(source: str, expected) -> None:
    stripped, constructs = strip_jsonc(source)
    assert json.loads(stripped) == expected
    assert JSONC_TRAILING_COMMAS in constructs


def test_a_leading_comma_stays_the_syntax_error_it_is() -> None:
    """``allowTrailingComma`` permits a comma *after* a member, so ``{,}`` is a
    parse error to OpenCode and has to stay one here."""
    stripped, _ = strip_jsonc("{,}")
    with pytest.raises(json.JSONDecodeError):
        json.loads(stripped)


def test_an_unterminated_block_comment_is_an_error_not_a_comment_to_end_of_file() -> (
    None
):
    """What OpenCode's parser reports. Reading the remainder as a comment would
    accept a file OpenCode refuses to load at all."""
    with pytest.raises(UnterminatedCommentError):
        strip_jsonc('{"a": 1} /* never closed')


def test_crlf_survives_a_line_comment_and_a_trailing_comma() -> None:
    source = '// a comment\r\n{\r\n  "a": 1,\r\n  "b": [2,],\r\n}\r\n'
    stripped, constructs = strip_jsonc(source)
    assert json.loads(stripped) == {"a": 1, "b": [2]}
    assert constructs == (JSONC_COMMENTS, JSONC_TRAILING_COMMAS)
    assert stripped.count("\r\n") == source.count("\r\n")


def test_the_stripper_keeps_every_offset_line_and_column() -> None:
    """Comments are blanked, not deleted, so a genuine syntax error further down
    the file is still reported at the line the user has to go and edit."""
    source = '{\n  // a comment as long as you like, and then some\n  "a": 1\n  "b": 2\n}\n'
    stripped, _ = strip_jsonc(source)
    assert len(stripped) == len(source)
    assert stripped.count("\n") == source.count("\n")

    with pytest.raises(json.JSONDecodeError) as excinfo:
        json.loads(stripped)
    # The reported position names the line the file actually has there.
    assert source.splitlines()[excinfo.value.lineno - 1].strip() == '"b": 2'


@pytest.mark.parametrize(
    ("source", "key", "value"),
    [
        (DOCS_FORMAT_EXAMPLE, "model", "anthropic/claude-sonnet-4-5"),
        (DOCS_AGENT_EXAMPLE, "$schema", "https://opencode.ai/config.json"),
    ],
)
def test_a_config_taken_verbatim_from_opencodes_docs_reads(
    tmp_path: Path, source: str, key: str, value: str
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(source, encoding="utf-8")

    read = read_opencode_config_source(config_path)
    assert read.data[key] == value
    assert read.is_jsonc


def test_the_read_reports_which_constructs_the_file_used(tmp_path: Path) -> None:
    """The flag is what the writer refuses on, so it has to be exact: a plain
    file must not be reported as JSONC."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)

    config_path.write_text('{"a": 1}\n', encoding="utf-8")
    plain = read_opencode_config_source(config_path)
    assert plain.jsonc_constructs == ()
    assert plain.is_jsonc is False

    config_path.write_text('{"a": 1, // c\n "b": [2,],}\n', encoding="utf-8")
    both = read_opencode_config_source(config_path)
    assert both.jsonc_constructs == (JSONC_COMMENTS, JSONC_TRAILING_COMMAS)
    assert both.data == {"a": 1, "b": [2]}


def test_the_jsonc_sibling_is_read_with_the_same_tolerance(tmp_path: Path) -> None:
    """OpenCode reads both files with one parser, and the sibling is the one
    users write comments in, so a caller that passes either path gets the same
    tolerance from this reader."""
    sibling = project_opencode_config_jsonc_path(tmp_path)
    sibling.parent.mkdir(parents=True)
    sibling.write_text(
        '// theirs\n{\n  "instructions": ["docs/theirs.md",],\n}\n', encoding="utf-8"
    )
    assert read_opencode_config(sibling) == {"instructions": ["docs/theirs.md"]}


def test_a_jsonc_config_is_edited_in_place(tmp_path: Path) -> None:
    """OpenCode reads a commented file, so the writer edits one rather than
    refusing it: the owned keys go in, and the user's comment and trailing
    commas stay where they were."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    original = (
        "{\n"
        '  // the model I keep meaning to change\n'
        '  "model": "anthropic/claude-sonnet-4-5",\n'
        '  "instructions": ["docs/house-style.md",],\n'
        "}\n"
    )
    config_path.write_text(original, encoding="utf-8")

    _write(tmp_path)

    text = config_path.read_text(encoding="utf-8")
    assert text.startswith(
        "{\n"
        '  // the model I keep meaning to change\n'
        '  "model": "anthropic/claude-sonnet-4-5",\n'
        '  "instructions": ["docs/house-style.md",],\n'
    )
    written = read_opencode_config(config_path)
    assert written["instructions"] == ["docs/house-style.md"]
    assert written["mcp"][MCP_SERVER_KEY]["command"] == ["/usr/bin/python3", "-m", "x"]
    assert written["plugin"] == ["file:///opt/openphysics/plugin.ts"]
    # A second pass changes no byte.
    before = config_path.read_bytes()
    _write(tmp_path)
    assert config_path.read_bytes() == before


def _refused_jsonc(config: dict) -> str:
    """A JSONC file holding ``config`` whose ``mcp`` key appears twice — the
    duplicate key on an edited path the editor refuses — so every write takes
    the hand-edit fallback. The parse keeps the later ``mcp``."""
    body = json.dumps({"mcp": {}, **config}, indent=2)
    return '// written by hand\n{\n  "mcp": "shadowed",\n' + body[2:] + "\n"


def test_a_jsonc_file_the_editor_refuses_is_left_with_the_hand_edits(
    tmp_path: Path,
) -> None:
    """The fallback: nothing is written, and the refusal opens with the
    approved sentence and lists the edits with the values the write would have
    used."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    original = _refused_jsonc({"model": "anthropic/claude-sonnet-4-5"})
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)

    assert config_path.read_text(encoding="utf-8") == original
    assert excinfo.value.event == "config_jsonc_manual"
    assert isinstance(excinfo.value, OpenCodeConfigError)
    message = str(excinfo.value)
    assert message.startswith(MANUAL_EDIT_OPENING.format(path=config_path) + " Make these ")
    assert message.startswith(
        f"OpenPhysics could not update its own entries in {config_path}, so the "
        "OpenPhysics keys were not written. Make these "
    )
    assert MCP_SERVER_KEY in message
    assert "/usr/bin/python3" in message
    assert "file:///opt/openphysics/plugin.ts" in message


def test_the_refusal_describes_the_merge_not_a_replacement(tmp_path: Path) -> None:
    """A user who follows the message has to end up where the writer would have
    put them. Each owned key is one sub-key or one array entry among the user's
    own, so the message asks for an addition and says the rest stays; a message
    quoting each key's whole new value would have them type over their own
    server, instruction file, and plugin."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        _refused_jsonc(
            {
                "mcp": {
                    "their-server": {
                        "type": "local",
                        "command": ["their-binary"],
                        "environment": {"THEIR_API_KEY": "sk-not-for-the-log"},
                    }
                },
                "instructions": ["docs/house-style.md"],
                "plugin": ["file:///opt/theirs/plugin.ts"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)

    assert "keeping every other value under those keys" in message
    # The plugin array gets an addition, not a value to type over.
    assert 'to "plugin"' in message
    assert f'set "{MCP_SERVER_KEY}" under "mcp"' in message
    # Their values are named by position, never quoted back: this message is
    # logged and rendered into the report, and an mcp entry holds credentials.
    assert "sk-not-for-the-log" not in message
    assert "their-server" not in message
    assert "docs/house-style.md" not in message


def test_the_refusal_says_update_where_an_openphysics_entry_is_already_there(
    tmp_path: Path,
) -> None:
    """The writer replaces its own plugin entry in place when the interpreter
    moves, and takes out an instructions entry it wrote before the guidance
    block. The hand edit is the same edit."""
    stale = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        _refused_jsonc(
            {
                "instructions": [stale],
                "plugin": [["file:///opt/openphysics/plugin.ts", {"python": "/gone"}]],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)

    assert f'remove {json.dumps(stale)} from "instructions"' in message
    assert 'update the OpenPhysics entry in "plugin"' in message


def test_a_plain_json_config_is_written_and_stays_byte_stable(tmp_path: Path) -> None:
    """The refusal is scoped to files that use JSONC: one that does not is
    merged exactly as before, and a second pass changes no byte."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps({"theme": "opencode"}, indent=2) + "\n", encoding="utf-8"
    )

    _write(tmp_path)
    first = config_path.read_bytes()
    _write(tmp_path)
    assert config_path.read_bytes() == first
    assert json.loads(first)["theme"] == "opencode"
    assert json.loads(first)["mcp"]["openphysics"]["type"] == "local"


def test_the_render_merges_into_a_jsonc_config(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text('{\n  "theme": "opencode", // mine\n}\n', encoding="utf-8")

    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "merge"
    assert target.setup_required is False
    text = config_path.read_text(encoding="utf-8")
    assert text.startswith('{\n  "theme": "opencode", // mine\n')
    assert MCP_SERVER_KEY in read_opencode_config(config_path)["mcp"]


def test_the_render_reports_a_refused_jsonc_config_as_a_manual_target(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    original = _refused_jsonc({"theme": "opencode"})
    config_path.write_text(original, encoding="utf-8")

    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    assert target.visibility_status == "unsupported"
    assert target.setup_required is True
    assert config_path.read_text(encoding="utf-8") == original
    # The note carries the hand edit, both owned keys with their values, and
    # the approved closing.
    note = target.compatibility_notes[0]
    assert note.startswith(MANUAL_EDIT_OPENING.format(path=config_path))
    assert MCP_SERVER_KEY in note
    assert "plugin" in note
    assert note.endswith(" " + _MANUAL_EDIT_NOTE)
    assert note.endswith(
        ". Make the edits above, or move the file aside, and recompose."
    )
    # The rest of the render still landed.
    assert (tmp_path / ".opencode" / "agent").is_dir()


def test_the_render_note_for_an_unparseable_file_says_repair(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("{not json", encoding="utf-8")

    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.compatibility_notes[0].endswith(" " + _REPAIR_NOTE)


# --- authoring mode --------------------------------------------------------


def test_the_adapter_writes_the_config_under_the_native_root(tmp_path: Path) -> None:
    """``provider_native_root`` is what redirects native artifacts into
    ``.tmp/native/`` in authoring mode; the writer must honour it rather than
    deriving the path from the workspace root."""

    class _Paths:
        def __init__(self, root: Path) -> None:
            self.root = root

    native = tmp_path / "elsewhere"
    target = OpenCodeAdapter()._write_config(_Paths(tmp_path), native_root=native)

    assert target.destination == str(native / ".opencode" / "opencode.json")
    assert not (tmp_path / ".opencode").exists()
    entry = json.loads((native / ".opencode" / "opencode.json").read_text(encoding="utf-8"))
    # The routing still points at the project, not at the native root.
    assert str(tmp_path.resolve()) in entry["mcp"]["openphysics"]["command"]


# --- the other major's entries: the strip, the rendered form, the hand edit ---

from openphysics.providers.opencode.config import (  # noqa: E402
    rendered_major,
    strip_openphysics_entries,
)

_SERVER_COMMAND = ["/usr/bin/python3", "-m", "openphysics.mcp.server", "--project-root", "/p"]
_V1_SHIM = "file:///opt/old-install/openphysics/hooks/_shim/opencode/plugin.ts"
_V2_DIR = "file:///opt/old-install/openphysics/hooks/_shim/opencode/v2"


def _v1_form(**extra: object) -> dict:
    config: dict = {
        "mcp": {MCP_SERVER_KEY: {"type": "local", "command": list(_SERVER_COMMAND)}},
        "plugin": [[_V1_SHIM, {"python": "/usr/bin/python3"}]],
    }
    config.update(extra)
    return config


def _v2_form(**extra: object) -> dict:
    config: dict = {
        "mcp": {
            "servers": {
                MCP_SERVER_KEY: {"type": "local", "command": list(_SERVER_COMMAND)}
            }
        },
        "plugins": [{"package": _V2_DIR, "options": {"python": "/usr/bin/python3"}}],
    }
    config.update(extra)
    return config


def test_the_strip_removes_the_opencode_2_entries_of_any_install() -> None:
    """Ownership is the marker and the tail, never this install's identity, so
    an entry a moved install left goes too."""
    config = _v2_form(theme="dark")
    config["mcp"]["servers"]["theirs"] = {"type": "local", "command": ["x"]}
    config["plugins"].insert(0, "their-plugin")
    assert strip_openphysics_entries(config, major=2) == {
        "mcp": {"servers": {"theirs": {"type": "local", "command": ["x"]}}},
        "plugins": ["their-plugin"],
        "theme": "dark",
    }


def test_the_strip_removes_the_opencode_1_entries_of_any_install() -> None:
    config = _v1_form()
    config["mcp"]["theirs"] = {"type": "local", "command": ["x"]}
    config["plugin"].append("their-plugin")
    assert strip_openphysics_entries(config, major=1) == {
        "mcp": {"theirs": {"type": "local", "command": ["x"]}},
        "plugin": ["their-plugin"],
    }


def test_a_container_goes_only_when_our_removal_emptied_it() -> None:
    assert strip_openphysics_entries(_v2_form(), major=2) == {}
    assert strip_openphysics_entries(_v1_form(), major=1) == {}
    empty = {"mcp": {"servers": {}}, "plugins": [], "plugin": []}
    assert strip_openphysics_entries(empty, major=2) == empty
    assert strip_openphysics_entries(empty, major=1) == empty


def test_the_strip_keeps_user_entries_and_removals() -> None:
    config = _v2_form()
    config["plugins"] += ["-openphysics", "their-plugin", {"package": "@acme/x"}]
    assert strip_openphysics_entries(config, major=2)["plugins"] == [
        "-openphysics",
        "their-plugin",
        {"package": "@acme/x"},
    ]


def test_the_strip_keeps_an_openphysics_server_entry_that_runs_something_else() -> None:
    """A marker-less ``openphysics`` server is the user's own."""
    config = {"mcp": {"servers": {MCP_SERVER_KEY: {"type": "local", "command": ["mine"]}}}}
    assert strip_openphysics_entries(config, major=2) == config


def test_the_strip_takes_a_bare_string_entry_of_ours() -> None:
    config = {"plugins": [_V2_DIR, "theirs"], "plugin": _V1_SHIM}
    assert strip_openphysics_entries(config, major=2) == {
        "plugins": ["theirs"],
        "plugin": _V1_SHIM,
    }
    assert strip_openphysics_entries(config, major=1) == {"plugins": [_V2_DIR, "theirs"]}


@pytest.mark.parametrize(
    "malformed",
    [
        {"mcp": []},
        {"mcp": {"servers": "x"}},
        {"plugins": {}},
        {"plugin": 3},
        {"mcp": {"servers": {MCP_SERVER_KEY: "x"}}},
        {"mcp": {MCP_SERVER_KEY: 7}},
    ],
)
def test_the_strip_and_the_reader_skip_a_malformed_owned_key(malformed: dict) -> None:
    for major in (1, 2):
        assert strip_openphysics_entries(malformed, major=major) == malformed
    assert rendered_major(malformed) is None


def test_a_1x_compose_over_a_2x_file_leaves_no_2x_entry(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps(_v2_form(theme="dark")), encoding="utf-8")

    write_opencode_config(
        tmp_path,
        mcp_entry=openphysics_mcp_entry(command=list(_SERVER_COMMAND)),
        plugin_target=plugin_spec(),
    )
    written = _config(tmp_path)

    assert "plugins" not in written
    assert "servers" not in written["mcp"]
    assert written["theme"] == "dark"
    assert rendered_major(written) == 1


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (_v1_form(), 1),
        (_v2_form(), 2),
        ({}, None),
        ({**_v2_form(), "plugin": [[_V1_SHIM, {}]]}, "mixed"),
        (
            {
                "mcp": {
                    MCP_SERVER_KEY: {"type": "local", "command": list(_SERVER_COMMAND)},
                    "servers": {
                        MCP_SERVER_KEY: {"type": "local", "command": list(_SERVER_COMMAND)}
                    },
                }
            },
            "mixed",
        ),
        ({"mcp": {MCP_SERVER_KEY: {"type": "local", "command": ["mine"]}}}, None),
        (
            {
                **_v2_form(),
                "mcp": {
                    MCP_SERVER_KEY: {"type": "local", "command": ["mine"]},
                    "servers": _v2_form()["mcp"]["servers"],
                },
            },
            2,
        ),
        ({"plugins": ["-openphysics"]}, None),
        ({"plugins": [_V2_DIR]}, 2),
        ({"plugin": _V1_SHIM}, 1),
        ({"mcp": {"servers": {}}, "plugins": []}, None),
    ],
)
def test_rendered_major_reads_the_strip_s_markers(config: dict, expected) -> None:
    assert rendered_major(config) == expected


_jsonc_with = _refused_jsonc


def test_the_1x_hand_edit_names_the_2x_entries_to_remove(tmp_path: Path) -> None:
    """A JSONC file the editor refuses never reaches the strip, so the hand edit
    carries it: one more counted edit, appended only when the other form's
    entries are there."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(_jsonc_with(_v2_form()), encoding="utf-8")

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)

    assert "Make these 3 edits by hand" in message
    assert (
        "Remove the OpenPhysics entries of the other OpenCode form: "
        f'mcp.servers.{MCP_SERVER_KEY}, the entry "{_V2_DIR}" of "plugins".'
    ) in message


def test_the_1x_hand_edit_names_an_instructions_entry_of_ours_once(tmp_path: Path) -> None:
    """Beside the other form's entries, our ``instructions`` entry is the
    writer's own removal, and the other form's line does not repeat it."""
    stale = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        _jsonc_with(_v2_form(instructions=[stale, "docs/house-style.md"])),
        encoding="utf-8",
    )

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)

    assert "Make these 4 edits by hand" in message
    assert message.count(json.dumps(stale)) == 1
    assert f'remove {json.dumps(stale)} from "instructions"' in message
    assert (
        "Remove the OpenPhysics entries of the other OpenCode form: "
        f'mcp.servers.{MCP_SERVER_KEY}, the entry "{_V2_DIR}" of "plugins".'
    ) in message


def test_the_1x_hand_edit_has_no_removal_line_without_2x_entries(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(_jsonc_with({"theme": "dark"}), encoding="utf-8")

    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    message = str(excinfo.value)

    assert "Make these 2 edits by hand" in message
    assert "other OpenCode form" not in message


@pytest.mark.parametrize(
    ("specifier", "ours"),
    [
        ("file:///opt/a/openphysics/hooks/_shim/opencode/plugin.ts", True),
        ("_shim/opencode/plugin.ts", True),
        ("C:\\op\\hooks\\_shim\\opencode\\plugin.ts", True),
        ("file:///home/u/my_shim/opencode/plugin.ts", False),
        ("file:///home/u/x_shim/opencode/plugin.ts", False),
    ],
)
def test_the_opencode_1_tail_starts_at_a_path_segment(specifier: str, ours: bool) -> None:
    from openphysics.providers.opencode.config import is_openphysics_v1_plugin_entry

    assert is_openphysics_v1_plugin_entry(specifier) is ours
    assert is_openphysics_v1_plugin_entry([specifier, {}]) is ours


# --- the JSONC editor ---------------------------------------------------------
#
# ``edit_text`` edits a JSONC file in place: the writers' and the retire pass's
# dict-level transforms decide the configuration, and the editor turns the
# file's text into one holding it, touching only the spans of OpenPhysics's own
# entries. The properties are checked over seeded generated files (no new test
# dependency), every transform each and a generic change of the user's own
# content: the edited text parses to exactly the transform's result, every
# comment outside an edited span is unchanged and every comment the generator
# placed among the user's own content survives, no container gains a trailing
# comma it did not have, a line an addition opens takes its neighbours'
# indentation, a second pass changes no byte, and a refused edit writes
# nothing.

import os
import random
import stat

from openphysics.providers.opencode import config as opencode_config
from openphysics.providers.opencode.config import (  # noqa: E402
    JsoncEditRefusedError,
    can_rewrite,
    edit_text,
    plan_edits,
)
from openphysics.providers.opencode.v2 import config as v2_config  # noqa: E402

_EDITOR_PYTHON = "/new/bin/python3"
_EDITOR_V1_SPEC = "file:///opt/op/openphysics/hooks/_shim/opencode/plugin.ts"
_EDITOR_V2_PACKAGE = "file:///opt/op/openphysics/hooks/_shim/opencode/v2"
_EDITOR_COMMAND = [_EDITOR_PYTHON, "-m", "openphysics.mcp.server", "--project-root", "/p"]


def _v1_write(data: dict) -> dict:
    return apply_openphysics_keys(
        data,
        mcp_entry=openphysics_mcp_entry(command=list(_EDITOR_COMMAND)),
        plugin_target=[_EDITOR_V1_SPEC, {"python": _EDITOR_PYTHON}],
    )


def _v2_write(data: dict) -> dict:
    return v2_config.apply_openphysics_keys(
        data,
        mcp_entry=v2_config.openphysics_mcp_entry(command=list(_EDITOR_COMMAND)),
        plugin_target={"package": _EDITOR_V2_PACKAGE, "options": {"python": _EDITOR_PYTHON}},
    )


def _retire(data: dict) -> dict:
    return strip_openphysics_entries(
        strip_openphysics_entries(data, major=1), major=2, instructions=True
    )


_TRANSFORMS = {"v1": _v1_write, "v2": _v2_write, "retire": _retire}


def _parse(text: str) -> dict:
    return opencode_config.parse_opencode_config_text(Path("generated.json"), text).data


def _same(left: object, right: object) -> bool:
    return opencode_config._same(left, right)


def _comment_spans(text: str) -> list[tuple[int, int]]:
    return opencode_config._scan_jsonc(text)[3]


class _JsoncFile:
    """One generated ``opencode.json``: its configuration, its JSONC text,
    and the comments placed among the user's own content, which no transform
    may take."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        rng = self.rng
        self.minified = rng.random() < 0.15
        self.unit = rng.choice(["  ", "    ", "\t"])
        self.endings = rng.choice(["\n", "\r\n", "\r", "mixed", "mixed"])
        self.serial = 0
        self.layouts: set[str] = set()
        self.protected: list[str] = []
        self.data = self._config()
        prefix = self._gap("", protected=True, line_ok=True)
        self.text = prefix + self._value(self.data, "", (), protected=True) + self._eol()

    # -- the configuration --------------------------------------------------------

    def _ours_v1(self) -> tuple[dict, list]:
        python = self.rng.choice([_EDITOR_PYTHON, "/old/bin/python3"])
        entry = {
            "type": "local",
            "command": [python, "-m", "openphysics.mcp.server", "--project-root", "/p"],
            "enabled": True,
            "timeout": 300_000,
        }
        return entry, [_EDITOR_V1_SPEC, {"python": python}]

    def _ours_v2(self) -> tuple[dict, dict]:
        python = self.rng.choice([_EDITOR_PYTHON, "/old/bin/python3"])
        entry = v2_config.openphysics_mcp_entry(
            command=[python, "-m", "openphysics.mcp.server", "--project-root", "/p"]
        )
        return entry, {"package": _EDITOR_V2_PACKAGE, "options": {"python": python}}

    def _mixed(self, user: list, ours: list) -> list:
        items = list(user) + list(ours)
        self.rng.shuffle(items)
        return items

    def _config(self) -> dict:
        rng = self.rng
        members: list[tuple[str, object]] = []
        if rng.random() < 0.5:
            members.append(("$schema", "https://opencode.ai/config.json"))
        if rng.random() < 0.7:
            members.append(
                ("theme", rng.choice(["a // not a comment", "b /* nor this */", 'q " {}[],:', "dark"]))
            )
        if rng.random() < 0.4:
            members.append(("keybinds", {"leader": "ctrl+x", "nested": {"deep": [1, 2.5, None, True]}}))
        if rng.random() < 0.4:
            members.append(("agent", {"build": {"model": "u/model", "tools": {"write": False}}}))
        forms = rng.choice([(), (1,), (2,), (1, 2)])
        v1 = self._ours_v1() if 1 in forms else None
        v2 = self._ours_v2() if 2 in forms else None
        mcp: dict = {}
        for index in range(rng.randrange(3)):
            mcp[f"user{index}"] = {"type": "local", "command": [f"user-bin-{index}"]}
        if v1 is not None:
            mcp[MCP_SERVER_KEY] = v1[0]
        if v2 is not None or rng.random() < 0.2:
            servers: dict = {}
            if rng.random() < 0.4:
                servers["theirs"] = {"type": "remote", "url": "https://x/mcp"}
            if v2 is not None:
                servers[MCP_SERVER_KEY] = v2[0]
            mcp["servers"] = servers
        if mcp or rng.random() < 0.2:
            members.append(("mcp", dict(self._shuffled(mcp))))
        user_plugins = [f"user-plugin-{index}.ts" for index in range(rng.randrange(3))]
        if v1 is not None:
            members.append(("plugin", self._mixed(user_plugins, [v1[1]] * rng.choice([1, 1, 2]))))
        elif user_plugins and rng.random() < 0.3:
            members.append(("plugin", user_plugins[0]))
        elif user_plugins:
            members.append(("plugin", user_plugins))
        user_entries = [f"user-v2-{index}" for index in range(rng.randrange(3))]
        if v2 is not None:
            members.append(("plugins", self._mixed(user_entries + ["-removed"], [v2[1]])))
        elif user_entries:
            members.append(("plugins", user_entries))
        ours = OPENPHYSICS_INSTRUCTIONS_PREFIX + "root_guidance.md"
        shape = rng.choice(["none", "user-string", "ours-string", "list"])
        if shape == "user-string":
            members.append(("instructions", "docs/house-style.md"))
        elif shape == "ours-string":
            members.append(("instructions", ours))
        elif shape == "list":
            users = [f"docs/u{index}.md" for index in range(rng.randrange(3))]
            members.append(("instructions", self._mixed(users, [ours] * rng.randrange(1, 3))))
        rng.shuffle(members)
        return dict(members)

    def _shuffled(self, mapping: dict) -> list:
        items = list(mapping.items())
        self.rng.shuffle(items)
        return items

    # -- the text ---------------------------------------------------------------

    def _eol(self) -> str:
        if self.minified:
            return ""
        if self.endings == "mixed":
            return self.rng.choice(["\n", "\r\n", "\r"])
        return self.endings

    def _break(self) -> str:
        """A line break, now and then after blanks at the end of the line or
        with a blank line after it."""
        text = self.rng.choice([" ", "\t", "   "]) if self.rng.random() < 0.1 else ""
        text += self._eol()
        if self.rng.random() < 0.1:
            self.layouts.add("blank line")
            text += self.rng.choice(["", "  "]) + self._eol()
        return text

    def _gap(
        self, indent: str, *, protected: bool, line_ok: bool = True, flat: bool = False
    ) -> str:
        """Nothing, or a comment, at a place JSONC allows one; a line comment
        brings its line break and the indentation that follows it. ``flat``
        keeps the comment on the line."""
        if self.rng.random() < 0.65:
            return ""
        self.serial += 1
        tag = f"c{self.serial}"
        flat = flat or self.minified
        if not flat and line_ok and self.rng.random() < 0.5:
            comment = f"// {tag} with // and /* inside"
            text = " " + comment + self._eol() + indent
        elif not flat and self.rng.random() < 0.3:
            comment = f"/* {tag} spans{self._eol()}{indent}two lines */"
            text = " " + comment + " "
        else:
            comment = f"/* {tag} with // and {{ inside */"
            text = " " + comment + " "
        if protected:
            self.protected.append(comment)
        return text

    def _key(self, key: str) -> str:
        if not self.minified and self.rng.random() < 0.2 and key and key[0] in "tmk":
            escaped = "\\u%04x" % ord(key[0])
            return '"' + escaped + json.dumps(key)[2:]
        return json.dumps(key, ensure_ascii=False)

    def _is_ours(self, path: tuple, value: object) -> bool:
        if path in {("mcp", MCP_SERVER_KEY), ("mcp", "servers", MCP_SERVER_KEY)}:
            return True
        if len(path) == 2 and path[0] in {"plugin", "plugins", "instructions"}:
            return (
                opencode_config.is_openphysics_v1_plugin_entry(value)
                or opencode_config.is_openphysics_v2_plugin_entry(value)
                or opencode_config.is_openphysics_instructions_entry(value)
            )
        return path == ("instructions",) and opencode_config.is_openphysics_instructions_entry(
            value
        )

    def _only_ours(self, value: object, path: tuple) -> bool:
        """Whether a removal of our entries empties ``value``, which then goes
        whole — with every comment inside it and around its member."""
        if isinstance(value, dict):
            items = [(member, path + (key,)) for key, member in value.items()]
        elif isinstance(value, list):
            items = [(member, path + (index,)) for index, member in enumerate(value)]
        else:
            return False
        return bool(items) and all(
            self._is_ours(child, member) or self._only_ours(member, child)
            for member, child in items
        )

    def _value(
        self, value: object, indent: str, path: tuple, *, protected: bool, flat: bool = False
    ) -> str:
        if isinstance(value, dict):
            items = [(key, member, path + (key,)) for key, member in value.items()]
            return self._container("{", "}", items, indent, path, protected, flat)
        if isinstance(value, list):
            items = [(None, member, path + (index,)) for index, member in enumerate(value)]
            return self._container("[", "]", items, indent, path, protected, flat)
        return json.dumps(value, ensure_ascii=False)

    def _container(self, opener, closer, items, indent, path, protected, flat) -> str:
        """One container in a layout of its own: ``expanded`` (an item a
        line, the closer on its own line; sometimes with leading commas),
        ``inline`` (everything on one line, and so everything inside it) or
        ``hybrid`` (the opener on the first item's line, the closer on the
        last item's line, or both). Each container takes its own indentation,
        separator spacing and comma style."""
        rng = self.rng
        if flat or self.minified:
            layout = "inline"
        else:
            layout = rng.choice(["expanded", "expanded", "expanded", "inline", "hybrid"])
        flat = layout == "inline"
        if items and not self.minified:
            self.layouts.add(layout)
        hybrid = rng.choice(["open", "close", "both"]) if layout == "hybrid" else None
        if flat:
            inner = indent
        else:
            step = rng.choice([self.unit, self.unit, self.unit, " ", "   ", "\t", "      "])
            if step != self.unit:
                self.layouts.add("own indentation")
            inner = indent + step
        first_on_line = layout == "expanded" or hybrid == "close"
        closer_on_line = layout == "expanded" or hybrid == "open"
        leading = layout == "expanded" and len(items) > 1 and rng.random() < 0.2
        if leading:
            self.layouts.add("leading commas")
        trailing = bool(items) and not leading and rng.random() < 0.4
        if self.minified:
            colon, space = ":", ""
        else:
            colon = rng.choice([": ", ": ", ":", " : ", ":   "])
            space = rng.choice([" ", " ", "", "  "])
        keep = protected
        parts = [opener]
        previous_mine = keep
        for index, (key, member, child) in enumerate(items):
            ours = self._is_ours(child, member) or self._only_ours(member, child)
            mine = keep and not ours
            if index and leading:
                # The separator opens the item's line; what follows the
                # previous value up to it goes with that value.
                parts.append(self._gap(inner, protected=previous_mine))
                parts.append(self._break() + inner + "," + rng.choice([" ", ""]))
                parts.append(self._gap(inner, protected=keep, line_ok=False))
            else:
                own_line = not flat and (index > 0 or first_on_line)
                parts.append(self._gap(inner, protected=keep, line_ok=own_line, flat=flat))
                if own_line:
                    parts.append(self._break() + inner)
                elif index:
                    parts.append(space)
            if key is not None:
                parts.append(self._key(key))
                parts.append(self._gap(inner, protected=mine, flat=flat))
                parts.append(colon)
                parts.append(self._gap(inner, protected=mine, flat=flat))
            parts.append(self._value(member, inner, child, protected=mine, flat=flat))
            last = index == len(items) - 1
            if not leading and (not last or trailing):
                parts.append(self._gap(inner, protected=mine, line_ok=False, flat=flat))
                parts.append(",")
            previous_mine = mine
        if items:
            if closer_on_line:
                parts.append(self._gap(inner, protected=keep))
                parts.append(self._break() + indent)
            else:
                parts.append(self._gap(inner, protected=keep, line_ok=False, flat=flat))
        parts.append(closer)
        return "".join(parts)


def _origin(edits: list[tuple[int, int, str]], position: int) -> int | None:
    """Where ``position`` of the edited text was in the original, or ``None``
    when it lies in text an edit put there."""
    delta = 0
    for start, end, replacement in edits:
        begin = start + delta
        if position < begin:
            break
        if position < begin + len(replacement):
            return None
        delta += len(replacement) - (end - start)
    return position - delta


def _containers(text: str) -> list:
    stripped, _constructs, trailing, _comments = opencode_config._scan_jsonc(text)
    pending = [opencode_config._span_tree(stripped, sorted(trailing))]
    nodes = []
    while pending:
        node = pending.pop()
        if node.kind != "scalar":
            nodes.append(node)
            pending.extend(node.values)
    return nodes


def _fills_an_empty_descendant(node, edits: list[tuple[int, int, str]]) -> bool:
    """Whether an edit carrying a line break lies inside a container ``node``
    held empty, which an addition fills in the file's layout."""
    pending = list(node.values)
    while pending:
        child = pending.pop()
        if child.kind == "scalar":
            continue
        if child.values:
            pending.extend(child.values)
            continue
        for start, end, replacement in edits:
            if (
                child.start < start
                and end < child.end
                and any(ending in replacement for ending in "\r\n")
            ):
                return True
    return False


def _check_layout(text: str, edited: str, edits: list[tuple[int, int, str]]) -> None:
    """Each container of the edited text against the one it was: a container
    without a trailing comma has none after the edit; a line an edit opened
    for an item takes the indentation of the container's first item (when
    that one had a line of its own); a container that held items on one line
    gains no line break, but from an edit inside a container it held empty
    (which an addition fills in the file's layout)."""
    before = opencode_config._Planner(text, opencode_config._scan_jsonc(text)[3])
    after = opencode_config._Planner(edited, opencode_config._scan_jsonc(edited)[3])
    originals = {node.end - 1: node for node in _containers(text)}
    for node in _containers(edited):
        closer = _origin(edits, node.end - 1)
        if closer is None:
            # Rendered whole by the edit.
            assert node.trailing is None, (text, edited)
            continue
        original = originals[closer]
        if original.trailing is None:
            assert node.trailing is None, (text, edited)
        if (
            original.values
            and before.multiline(original)
            and before.blank(before.line_start(original.starts[0]), original.starts[0])
        ):
            indent = before.indent_of_line(original.starts[0])
            for start in node.starts:
                line = after.line_start(start)
                if _origin(edits, line) is None and after.blank(line, start):
                    assert after.indent_of_line(start) == indent, (text, edited)
        if (
            original.values
            and not any(ending in text[original.start : original.end] for ending in "\r\n")
            and not _fills_an_empty_descendant(original, edits)
        ):
            assert not any(ending in edited[node.start : node.end] for ending in "\r\n"), (
                text,
                edited,
            )


def _check_edit(text: str, old: dict, new: dict, protected: list[str]) -> str:
    edits = plan_edits(text, old, new)
    edited = edit_text(text, old, new)
    assert _same(_parse(edited), new), edited
    _check_layout(text, edited, edits)
    # Every comment outside an edited span is unchanged, where the edits put it.
    for start, end in _comment_spans(text):
        if any(begin < end and start < finish or start < begin < end for begin, finish, _ in edits):
            continue
        shift = sum(len(new_text) - (finish - begin) for begin, finish, new_text in edits if finish <= start and begin < start)
        assert edited[start + shift : end + shift] == text[start:end], (text, edited)
    # Every comment among the user's own content is still there.
    for comment in protected:
        assert edited.count(comment) == text.count(comment), (comment, text, edited)
    # Idempotent: a second pass changes no byte.
    assert edit_text(edited, _parse(edited), new) == edited
    return edited


def _fresh(rng: random.Random, serial: int) -> object:
    """A value no generated file holds, of any JSON shape."""
    return rng.choice(
        [
            f"new {serial} // not a comment",
            serial,
            serial + 0.5,
            True,
            None,
            'q " {}[],:',
            {},
            [],
            {f"k{serial}": [serial, "a", {"deep": None}]},
            [serial, {"x": [f"y{serial}"]}],
        ]
    )


def _mutated(rng: random.Random, data: dict) -> dict:
    """``data`` after one to four generic changes, each in a container picked
    at any depth: a member or element deleted, a member added, an element
    inserted at the front, in the middle or at the end, a value replaced, or
    a value duplicated (an element copied to another place in its array, a
    member's value under a new key)."""
    new = copy.deepcopy(data)
    for serial in range(rng.randint(1, 4)):
        containers: list = []
        pending: list = [new]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                containers.append(value)
                pending.extend(value.values())
            elif isinstance(value, list):
                containers.append(value)
                pending.extend(value)
        target = rng.choice(containers)
        change = rng.choice(["delete", "insert", "replace", "duplicate"])
        if isinstance(target, dict):
            keys = list(target)
            if change == "delete" and keys:
                del target[rng.choice(keys)]
            elif change == "replace" and keys:
                target[rng.choice(keys)] = _fresh(rng, serial)
            elif change == "duplicate" and keys:
                key = rng.choice(keys)
                target[f"{key} copy {serial}"] = copy.deepcopy(target[key])
            else:
                target[f"new {serial}"] = _fresh(rng, serial)
        else:
            size = len(target)
            if change == "delete" and size:
                del target[rng.randrange(size)]
            elif change == "replace" and size:
                target[rng.randrange(size)] = _fresh(rng, serial)
            elif change == "duplicate" and size:
                target.insert(rng.randrange(size + 1), copy.deepcopy(rng.choice(target)))
            else:
                where = rng.choice([0, rng.randrange(size + 1), size])
                target.insert(where, _fresh(rng, serial))
    return new


@pytest.mark.parametrize("seed", range(160))
def test_the_editor_over_generated_jsonc(seed: int) -> None:
    generated = _JsoncFile(seed)
    data = _parse(generated.text)
    assert _same(data, generated.data), generated.text
    for name, transform in _TRANSFORMS.items():
        new = transform(_parse(generated.text))
        edited = _check_edit(generated.text, data, new, generated.protected)
        # The transform has nothing left to do on the edited file.
        assert _same(transform(_parse(edited)), _parse(edited)), name
    # Generic changes reach what the transforms never ask for: an element
    # inserted at the front or in the middle of an array, a container emptied
    # and refilled. They may take the user's own content, so only the
    # comments outside the edited spans are checked.
    rng = random.Random(seed)
    for _ in range(4):
        _check_edit(generated.text, data, _mutated(rng, data), [])


def test_the_generator_reaches_the_shapes_the_plan_names() -> None:
    """The seeds above cover each named shape at least once."""
    texts = [_JsoncFile(seed) for seed in range(160)]
    joined = [file.text for file in texts]
    layouts = set().union(*(file.layouts for file in texts))
    assert layouts == {
        "expanded",
        "inline",
        "hybrid",
        "leading commas",
        "own indentation",
        "blank line",
    }
    # A non-empty inline container inside a file that is not minified.
    assert any(not file.minified and "inline" in file.layouts for file in texts)
    assert any("\r" in text.replace("\r\n", "") for text in joined)
    assert any("\r\n" in text and "\n" in text.replace("\r\n", "") for text in joined)
    assert any(file.minified for file in texts)
    assert any("\\u00" in text for text in joined)
    assert any(isinstance(file.data.get("plugin"), str) for file in texts)
    assert any(isinstance(file.data.get("instructions"), str) for file in texts)
    assert any(
        "servers" in file.data.get("mcp", {}) and MCP_SERVER_KEY in file.data.get("mcp", {})
        for file in texts
    )
    assert any(
        isinstance(file.data.get("plugin"), list)
        and len(file.data["plugin"]) >= 3
        and opencode_config.is_openphysics_v1_plugin_entry(file.data["plugin"][0])
        and not opencode_config.is_openphysics_v1_plugin_entry(file.data["plugin"][1])
        and opencode_config.is_openphysics_v1_plugin_entry(file.data["plugin"][-1])
        for file in texts
    )
    closers = set()
    for text in joined:
        stripped, _constructs, trailing, _comments = opencode_config._scan_jsonc(text)
        for comma in trailing:
            closers.add(stripped[comma + 1 :].lstrip()[:1])
    assert closers == {"}", "]"}


# --- the editor's named shapes ------------------------------------------------


def _edit(text: str, transform=_v1_write) -> str:
    old = _parse(text)
    return _check_edit(text, old, transform(_parse(text)), [])


def test_a_major_switch_deletes_one_member_and_inserts_another_in_one_object() -> None:
    """The OpenCode 1 → 2 write deletes ``mcp.openphysics`` and inserts
    ``mcp.servers`` in the same object: one comma between each pair, the
    user's server and its comment kept."""
    text = (
        "{\n"
        '  "mcp": {\n'
        '    "theirs": {"type": "local", "command": ["t"]}, // their server\n'
        '    "openphysics": {"type": "local", "command": ["/old", "-m", "openphysics.mcp.server"]}\n'
        "  }\n"
        "}\n"
    )
    edited = _edit(text, _v2_write)
    assert edited.startswith(
        "{\n"
        '  "mcp": {\n'
        '    "theirs": {"type": "local", "command": ["t"]}, // their server\n'
        '    "servers": {\n'
        '      "openphysics": {\n'
    )
    assert '"openphysics": {"type": "local", "command": ["/old"' not in edited


def test_a_comment_inside_a_replaced_entry_goes_with_it() -> None:
    """Our plugin element is replaced whole when its options change; a comment
    inside it is part of what is replaced, and the comment beside it stays.
    Inside our MCP entry only the value that changed is edited, so a comment
    beside that value stays too."""
    text = (
        "{\n"
        "  // beside our entries\n"
        f'  "plugin": [["{_EDITOR_V1_SPEC}", /* inside ours */ {{"python": "/old"}}]],\n'
        '  "mcp": {"openphysics": {"type": "local", /* beside the command */ '
        '"command": ["/old", "-m", "openphysics.mcp.server"]}}\n'
        "}\n"
    )
    edited = _edit(text)
    assert "// beside our entries" in edited
    assert "/* inside ours */" not in edited
    assert '"type": "local", /* beside the command */ "command": ["/new/bin/python3"' in edited


def test_interleaved_arrays_keep_the_user_s_elements_out_of_every_edited_span() -> None:
    ours_old = [_EDITOR_V1_SPEC, {"python": "/old/bin/python3"}]
    text = (
        "{\n"
        '  "plugin": [\n'
        f"    {json.dumps(ours_old)},\n"
        '    "user.ts", // the user\'s\n'
        f"    {json.dumps(ours_old)},\n"
        "  ],\n"
        '  "instructions": ["docs/a.md", ".openphysics/generated/opencode/x.md", "docs/b.md"]\n'
        "}\n"
    )
    old = _parse(text)
    new = _v1_write(_parse(text))
    assert new["plugin"] == [[_EDITOR_V1_SPEC, {"python": _EDITOR_PYTHON}], "user.ts"]
    edited = _check_edit(text, old, new, [])
    for start, end, _ in plan_edits(text, old, new):
        assert '"user.ts"' not in text[start:end]
        assert '"docs/a.md"' not in text[start:end]
        assert '"docs/b.md"' not in text[start:end]
    assert '    "user.ts", // the user\'s\n' in edited
    retired = _retire(_parse(text))
    assert retired["plugin"] == ["user.ts"]
    assert '"user.ts"' in _check_edit(text, old, retired, ["// the user's"])


def test_an_addition_lands_after_a_block_comment_that_spans_lines() -> None:
    """The line break an addition goes after is one outside every comment: a
    block comment that runs over a line break after the last member keeps
    its text, and the member goes after it."""
    text = '{\n  "theme": "dark" /* a note\n     on two lines */\n}\n'
    edited = _edit(text)
    assert edited.startswith('{\n  "theme": "dark", /* a note\n     on two lines */\n  "mcp": {')


def test_a_string_valued_plugin_becomes_a_list_holding_it() -> None:
    edited = _edit('{\n  // mine\n  "plugin": "user.ts",\n}\n')
    assert _parse(edited)["plugin"][0] == "user.ts"
    assert edited.startswith('{\n  // mine\n  "plugin": [\n    "user.ts",\n')


def test_crlf_and_tabs_are_the_inserted_lines_too() -> None:
    edited = _edit('{\r\n\t// mine\r\n\t"theme": "dark"\r\n}\r\n')
    assert "\n" not in edited.replace("\r\n", "")
    assert '\r\n\t"mcp": {\r\n\t\t"openphysics": {' in edited


def test_a_minified_file_stays_on_one_line() -> None:
    edited = _edit('{"theme":"dark",/*c*/"mcp":{"x":{"type":"local","command":["y"]}}}')
    assert "\n" not in edited
    assert edited.startswith('{"theme":"dark",/*c*/"mcp":{"x":{"type":"local","command":["y"]},"openphysics":{')


def test_a_duplicate_key_on_an_edited_path_is_refused() -> None:
    text = '{\n  // two\n  "mcp": {"a": {}},\n  "mcp": {"b": {}}\n}\n'
    with pytest.raises(JsoncEditRefusedError):
        edit_text(text, _parse(text), _v1_write(_parse(text)))


def test_a_duplicate_key_off_the_edited_path_is_kept() -> None:
    text = '{\n  // two\n  "theme": "a",\n  "theme": "b"\n}\n'
    edited = _edit(text)
    assert '  "theme": "a",\n  "theme": "b",\n' in edited


_RETIRED_SERVER = json.dumps(
    {"type": "local", "command": list(_EDITOR_COMMAND)}, ensure_ascii=False
)


def test_retiring_the_last_member_after_a_user_member_leaves_no_dangling_comma() -> None:
    """The survivor's comma preceded the member the retire pass takes, and now
    precedes nothing: it goes, in an object and in an array."""
    text = (
        "{\n"
        "  // mine\n"
        '  "theme": "dark",\n'
        f'  "mcp": {{"openphysics": {_RETIRED_SERVER}}}\n'
        "}\n"
    )
    assert _edit(text, _retire) == '{\n  // mine\n  "theme": "dark"\n}\n'
    text = (
        "{\n"
        "  // mine\n"
        f'  "plugin": ["u.ts", [{json.dumps(_EDITOR_V1_SPEC)}, {{}}]]\n'
        "}\n"
    )
    assert _edit(text, _retire) == '{\n  // mine\n  "plugin": ["u.ts"]\n}\n'


def test_a_container_emptied_and_refilled_keeps_the_comment_its_line_break_is_in() -> None:
    """The only line break between the opener and the closer is inside a
    comment, so the items go right after the opener on lines of their own,
    and the comment follows them on a new line."""
    text = '{\n  "mcp": { /* their\n   note */ "theirs": {}}\n}\n'
    old = _parse(text)
    new = {"mcp": {"other": 1}}
    edited = _check_edit(text, old, new, ["/* their\n   note */"])
    assert edited == '{\n  "mcp": {\n    "other": 1\n   /* their\n   note */}\n}\n'


def test_an_edit_of_a_text_that_does_not_hold_the_configuration_is_refused() -> None:
    text = '{\n  // mine\n  "theme": "dark"\n}\n'
    with pytest.raises(JsoncEditRefusedError, match="does not hold"):
        plan_edits(text, {"theme": "light"}, {"theme": "light", "x": 1})


def test_two_edits_that_meet_are_refused(monkeypatch) -> None:
    """The planner's own check, against a plan that inserts twice at one
    offset: the order of the two texts would be a guess."""
    text = '{\n  // mine\n  "theme": "dark"\n}\n'

    def twice(self, root, old, new):
        self.edits.extend([(root.end - 1, root.end - 1, "a"), (root.end - 1, root.end - 1, "b")])

    monkeypatch.setattr(opencode_config._Planner, "plan", twice)
    with pytest.raises(JsoncEditRefusedError, match="two edits meet"):
        plan_edits(text, _parse(text), _parse(text))


def test_no_change_edits_nothing() -> None:
    text = '{\n  // mine\n  "theme": "dark",\n}\n'
    assert plan_edits(text, _parse(text), _parse(text)) == []
    assert edit_text(text, _parse(text), _parse(text)) == text


def test_a_comments_only_file_is_refused_as_not_json(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("// nothing but this\n", encoding="utf-8")
    with pytest.raises(OpenCodeConfigError, match="is not valid JSON"):
        _write(tmp_path)
    assert config_path.read_text(encoding="utf-8") == "// nothing but this\n"


# --- the guard and the write --------------------------------------------------


def _jsonc_project(tmp_path: Path, text: str = '{\n  // mine\n  "theme": "dark",\n}\n') -> Path:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(text, encoding="utf-8")
    return config_path


def test_an_edit_that_does_not_read_back_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    """The guard: the edited text is parsed before the file is touched, and
    one that is not exactly the intended configuration is the hand-edit
    fallback."""
    config_path = _jsonc_project(tmp_path)
    before = config_path.read_bytes()
    monkeypatch.setattr(
        opencode_config, "edit_text", lambda text, old, new: text.replace('"dark"', '"light"')
    )
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    assert config_path.read_bytes() == before
    assert not can_rewrite(
        config_path,
        transform=lambda data: apply_openphysics_keys(
            data, mcp_entry={"type": "local"}, plugin_target="file:///p.ts"
        ),
    )


def test_a_value_of_another_type_does_not_pass_the_guard(tmp_path: Path, monkeypatch) -> None:
    """``true`` is not ``1``: the guard compares JSON values, not Python ones."""
    config_path = _jsonc_project(tmp_path, '{\n  // mine\n  "flag": true\n}\n')
    real = opencode_config.edit_text
    monkeypatch.setattr(
        opencode_config,
        "edit_text",
        lambda text, old, new: real(text, old, new).replace('"flag": true', '"flag": 1'),
    )
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    assert '"flag": true' in config_path.read_text(encoding="utf-8")


def _deep(depth: int) -> str:
    return "// deep\n{\"a\": " + "[" * depth + "]" * depth + "}\n"


def test_deep_user_nesting_beside_our_entries_is_edited_without_recursion(
    tmp_path: Path,
) -> None:
    """The span tree and the comparisons walk with an explicit stack, so a
    nesting the parser reads is one the editor edits."""
    config_path = _jsonc_project(tmp_path, _deep(3_000))
    _write(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    assert text.startswith('// deep\n{"a": ' + "[" * 3_000)
    assert MCP_SERVER_KEY in read_opencode_config(config_path)["mcp"]


def test_nesting_past_the_parser_s_depth_is_a_refusal_not_a_raise(tmp_path: Path) -> None:
    config_path = _jsonc_project(tmp_path, _deep(100_000))
    before = config_path.read_bytes()
    with pytest.raises(OpenCodeConfigError):
        _write(tmp_path)
    assert config_path.read_bytes() == before
    assert can_rewrite(config_path, transform=_v1_write) is False


def test_a_file_that_is_not_utf_8_is_a_refusal_not_a_raise(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_bytes('{"theme": "café"}\n'.encode("latin-1"))
    with pytest.raises(OpenCodeConfigError, match="could not be read"):
        read_opencode_config_source(config_path)
    with pytest.raises(OpenCodeConfigError):
        _write(tmp_path)
    assert can_rewrite(config_path, transform=_v1_write) is False


def test_line_endings_are_read_as_they_are_on_disk(tmp_path: Path) -> None:
    """The reader decodes bytes without newline translation, so an edit's
    offsets are the file's and a CRLF file stays CRLF."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_bytes(b'{\r\n  // mine\r\n  "theme": "dark"\r\n}\r\n')
    _write(tmp_path)
    data = config_path.read_bytes()
    assert data.startswith(b'{\r\n  // mine\r\n  "theme": "dark",\r\n')
    assert b"\n" not in data.replace(b"\r\n", b"")


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlinks and modes")
def test_a_symlinked_file_keeps_its_link_and_the_target_its_mode(tmp_path: Path) -> None:
    target = tmp_path / "shared" / "opencode.json"
    target.parent.mkdir()
    target.write_text('{\n  // mine\n  "theme": "dark"\n}\n', encoding="utf-8")
    target.chmod(0o640)
    link = tmp_path / ".opencode" / "opencode.json"
    link.parent.mkdir()
    link.symlink_to(target)

    _write(tmp_path)

    assert link.is_symlink()
    assert os.readlink(link) == str(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    text = target.read_text(encoding="utf-8")
    assert text.startswith('{\n  // mine\n  "theme": "dark",\n')
    assert MCP_SERVER_KEY in read_opencode_config(target)["mcp"]
    assert sorted(path.name for path in target.parent.iterdir()) == ["opencode.json"]


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_a_read_only_jsonc_file_is_the_fallback(tmp_path: Path) -> None:
    """``os.replace`` would replace a read-only file in a writable directory;
    the writer refuses it as readiness's dry run does."""
    config_path = _jsonc_project(tmp_path)
    before = config_path.read_bytes()
    config_path.chmod(0o444)
    try:
        with pytest.raises(OpenCodeConfigNeedsManualEditError):
            _write(tmp_path)
        assert can_rewrite(config_path, transform=_v1_write) is False
    finally:
        config_path.chmod(0o644)
    assert config_path.read_bytes() == before


def test_a_file_another_process_holds_is_the_fallback(tmp_path: Path, monkeypatch) -> None:
    """Windows refuses ``os.replace`` over a file another process has open
    (``PermissionError``); the writer turns it into the hand-edit fallback and
    leaves no temporary file behind."""
    config_path = _jsonc_project(tmp_path)
    before = config_path.read_bytes()

    def held(source, destination):
        raise PermissionError(13, "The process cannot access the file", str(destination))

    monkeypatch.setattr(opencode_config.os, "replace", held)
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    assert config_path.read_bytes() == before
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]


def test_a_file_changed_during_the_edit_is_not_replaced(tmp_path: Path, monkeypatch) -> None:
    """The target is re-read just before the replace; a write that landed
    since the edit was planned wins, and an edit that meets a second one
    becomes the fallback."""
    config_path = _jsonc_project(tmp_path)
    real_mkstemp = opencode_config.tempfile.mkstemp

    edits: list[str] = []

    def racing(*args, **kwargs):
        edits.append(f'{{\n  // theirs, just now\n  "theme": "light {len(edits)}"\n}}\n')
        config_path.write_text(edits[-1], encoding="utf-8")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(opencode_config.tempfile, "mkstemp", racing)
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    # Read and planned once more after the first change, and left after the second.
    assert len(edits) == 2
    assert config_path.read_text(encoding="utf-8") == edits[-1]
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]


def test_a_refused_jsonc_edit_writes_nothing(tmp_path: Path) -> None:
    config_path = _jsonc_project(tmp_path, _refused_jsonc({"theme": "dark"}))
    before = config_path.read_bytes()
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    assert config_path.read_bytes() == before
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]


def _long_instructions(users: int) -> str:
    """A JSONC file whose ``instructions`` holds ``users`` entries of the
    user's between two of ours, so the merge changes both ends and the editor
    aligns the whole array: ``users + 2`` elements against ``users``."""
    stale = OPENPHYSICS_INSTRUCTIONS_PREFIX + "*.md"
    entries = [stale, *(f"docs/{index}.md" for index in range(users)), stale]
    return "// mine\n" + json.dumps({"instructions": entries}) + "\n"


def test_an_array_too_long_to_align_is_the_fallback(tmp_path: Path) -> None:
    """Past :data:`_LCS_LIMIT` cells the editor refuses rather than align: the
    write is the hand-edit fallback, the dry run agrees, and the file is as it
    was. One just under the limit is edited."""
    assert 502 * 500 > opencode_config._LCS_LIMIT >= 500 * 498
    config_path = _jsonc_project(tmp_path, _long_instructions(500))
    before = config_path.read_bytes()
    text = before.decode("utf-8")
    with pytest.raises(JsoncEditRefusedError, match="too long to align"):
        plan_edits(text, _parse(text), _v1_write(_parse(text)))
    assert can_rewrite(config_path, transform=_v1_write) is False
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    assert config_path.read_bytes() == before
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]

    under = _jsonc_project(tmp_path / "under", _long_instructions(498))
    _write(tmp_path / "under")
    assert read_opencode_config(under)["instructions"] == [
        f"docs/{index}.md" for index in range(498)
    ]
    assert under.read_text(encoding="utf-8").startswith('// mine\n{"instructions": ["docs/0.md"')


_POSIX_PERMISSIONS = pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)


@_POSIX_PERMISSIONS
def test_a_jsonc_file_in_a_read_only_directory_is_the_fallback(tmp_path: Path) -> None:
    """The in-place write creates its temporary file beside the target, so a
    writable JSONC file in a directory the account may not write is one the
    writer cannot replace; the dry run says so too, and nothing is left."""
    config_path = _jsonc_project(tmp_path)
    before = config_path.read_bytes()
    config_path.parent.chmod(0o555)
    try:
        assert can_rewrite(config_path, transform=_v1_write) is False
        with pytest.raises(OpenCodeConfigNeedsManualEditError):
            _write(tmp_path)
    finally:
        config_path.parent.chmod(0o755)
    assert config_path.read_bytes() == before
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]


@_POSIX_PERMISSIONS
def test_a_plain_json_file_in_a_read_only_directory_is_written_as_before(
    tmp_path: Path,
) -> None:
    """Plain JSON is written over the file itself, which needs no directory
    entry: the write and the dry run are what they always were."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text('{"theme": "dark"}\n', encoding="utf-8")
    config_path.parent.chmod(0o555)
    try:
        assert can_rewrite(config_path, transform=_v1_write) is True
        _write(tmp_path)
    finally:
        config_path.parent.chmod(0o755)
    assert MCP_SERVER_KEY in _config(tmp_path)["mcp"]


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("read_only", ["link", "target"])
def test_a_symlinked_jsonc_file_is_written_by_its_target_s_directory(
    tmp_path: Path, read_only: str
) -> None:
    """The temporary file goes beside the file the link names, so that file's
    directory decides: a read-only directory holding the link is no refusal,
    and a read-only one holding the target is. The dry run agrees both ways,
    and the link stays a link."""
    target = tmp_path / "shared" / "opencode.json"
    target.parent.mkdir()
    target.write_text('{\n  // mine\n  "theme": "dark"\n}\n', encoding="utf-8")
    link = tmp_path / ".opencode" / "opencode.json"
    link.parent.mkdir()
    link.symlink_to(target)
    before = target.read_bytes()
    locked = link.parent if read_only == "link" else target.parent
    locked.chmod(0o555)
    try:
        writable = can_rewrite(link, transform=_v1_write)
        if read_only == "link":
            _write(tmp_path)
        else:
            with pytest.raises(OpenCodeConfigNeedsManualEditError):
                _write(tmp_path)
    finally:
        locked.chmod(0o755)
    assert writable is (read_only == "link")
    assert link.is_symlink()
    assert os.readlink(link) == str(target)
    if read_only == "link":
        assert MCP_SERVER_KEY in read_opencode_config(target)["mcp"]
    else:
        assert target.read_bytes() == before
    assert sorted(path.name for path in target.parent.iterdir()) == ["opencode.json"]


def test_a_missing_file_in_a_writable_directory_is_one_the_writer_can_write(
    tmp_path: Path,
) -> None:
    """A write that creates the file has nothing to land on yet: the dry run
    is ``True``, and the write creates it."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    assert can_rewrite(config_path, transform=_v1_write) is True
    _write(tmp_path)
    assert MCP_SERVER_KEY in _config(tmp_path)["mcp"]


@_POSIX_PERMISSIONS
def test_a_locked_opencode_directory_is_not_one_the_writer_can_rewrite(
    tmp_path: Path,
) -> None:
    """Even the existence check raises inside a directory the account may not
    search; the dry run answers ``False`` instead of raising."""
    config_path = _jsonc_project(tmp_path)
    config_path.parent.chmod(0o000)
    try:
        assert can_rewrite(config_path, transform=_v1_write) is False
    finally:
        config_path.parent.chmod(0o755)


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_a_configuration_that_cannot_be_encoded_is_a_refusal_not_a_raise(
    tmp_path: Path, jsonc: bool
) -> None:
    """A ``\\ud800`` escape decodes to a lone surrogate, which the merge moves
    into the ``plugin`` list and no UTF-8 text can hold: the write is refused
    with the hand edits, the dry run agrees, and the file is as it was."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    text = ("// mine\n" if jsonc else "") + '{"plugin": "\\ud800"}\n'
    config_path.write_text(text, encoding="utf-8")
    with pytest.raises(OpenCodeConfigNeedsManualEditError) as excinfo:
        _write(tmp_path)
    assert str(excinfo.value).startswith(MANUAL_EDIT_OPENING.format(path=config_path))
    assert can_rewrite(config_path, transform=_v1_write) is False
    assert config_path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_the_compose_over_a_configuration_that_cannot_be_encoded_does_not_raise(
    tmp_path: Path, jsonc: bool
) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    text = ("// mine\n" if jsonc else "") + '{"plugin": "\\ud800"}\n'
    config_path.write_text(text, encoding="utf-8")
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0].endswith(" " + _MANUAL_EDIT_NOTE)
    assert config_path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_an_integer_past_the_parser_s_digit_limit_is_a_refusal_not_a_raise(
    tmp_path: Path, jsonc: bool
) -> None:
    """``json.loads`` raises ``ValueError`` for an integer literal over 4,300
    digits; it is the reader's "could not be read" refusal, as nesting too
    deep to walk is."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    text = ("// mine\n" if jsonc else "") + '{"n": ' + "1" * 5_000 + "}\n"
    config_path.write_text(text, encoding="utf-8")
    with pytest.raises(OpenCodeConfigError, match="could not be read"):
        read_opencode_config_source(config_path)
    with pytest.raises(OpenCodeConfigError, match="could not be read"):
        _write(tmp_path)
    assert can_rewrite(config_path, transform=_v1_write) is False
    assert config_path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
def test_a_null_instructions_is_left_as_it_is(tmp_path: Path, jsonc: bool) -> None:
    """``null`` holds none of OpenPhysics's entries, so the writer leaves the
    member as the user wrote it, as it does a string or ``[]``."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    text = ("// mine\n" if jsonc else "") + '{"instructions": null}\n'
    config_path.write_text(text, encoding="utf-8")
    _write(tmp_path)
    written = read_opencode_config(config_path)
    assert "instructions" in written and written["instructions"] is None
    assert MCP_SERVER_KEY in written["mcp"]
    if jsonc:
        assert config_path.read_text(encoding="utf-8").startswith(
            '// mine\n{"instructions": null, '
        )


def test_a_temporary_file_that_cannot_be_removed_still_leaves_the_refusal(
    tmp_path: Path, monkeypatch
) -> None:
    """A failed replace whose cleanup fails too is still the hand-edit
    fallback, with the target as it was."""
    config_path = _jsonc_project(tmp_path)
    before = config_path.read_bytes()

    def refused(source, destination):
        raise PermissionError(13, "refused", str(destination))

    def stuck(path):
        raise PermissionError(13, "stuck", str(path))

    real_unlink = os.unlink
    monkeypatch.setattr(opencode_config.os, "replace", refused)
    monkeypatch.setattr(opencode_config.os, "unlink", stuck)
    with pytest.raises(OpenCodeConfigNeedsManualEditError):
        _write(tmp_path)
    monkeypatch.undo()
    assert config_path.read_bytes() == before
    left = [path for path in config_path.parent.iterdir() if path.name != "opencode.json"]
    assert len(left) == 1 and left[0].name.endswith(".tmp")
    real_unlink(left[0])


def test_the_in_place_rewrite_takes_only_a_jsonc_file_and_writes_only_a_change(
    tmp_path: Path,
) -> None:
    """The retire pass's route: a plain-JSON file is refused (that pass writes
    one itself), and a JSONC file the transform does not change is not
    written."""
    plain = tmp_path / "plain" / "opencode.json"
    plain.parent.mkdir()
    plain.write_text('{"theme": "dark"}\n', encoding="utf-8")
    with pytest.raises(JsoncEditRefusedError, match="is not a JSONC file"):
        opencode_config.rewrite_in_place(plain, _retire)
    config_path = _jsonc_project(tmp_path)
    before = config_path.stat().st_mtime_ns, config_path.read_bytes()
    assert opencode_config.rewrite_in_place(config_path, _retire) is False
    assert (config_path.stat().st_mtime_ns, config_path.read_bytes()) == before


# --- a path that holds no regular file ------------------------------------------------


@pytest.mark.skipif(
    os.name != "posix" or not Path("/dev/zero").exists(),
    reason="named pipes and /dev/zero are POSIX here",
)
@pytest.mark.parametrize("kind", ["pipe", "device"])
def test_a_pipe_or_a_device_could_not_be_read_and_nothing_waits(
    tmp_path: Path, kind: str
) -> None:
    import threading

    path = tmp_path / "opencode.json"
    if kind == "pipe":
        os.mkfifo(path)
    else:
        path.symlink_to("/dev/zero")
    outcome: dict[str, object] = {}

    def run() -> None:
        for name, call in (
            ("text", opencode_config.read_opencode_config_text),
            ("source", opencode_config.read_opencode_config_source),
        ):
            try:
                call(path)
            except opencode_config.OpenCodeConfigError as exc:
                outcome[name] = str(exc)
        outcome["sibling"] = opencode_config.read_jsonc_sibling(path)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    if worker.is_alive():
        if kind == "pipe":
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail("a read of a pipe or a device did not return")
    assert outcome["text"] == outcome["source"] == f"{path} could not be read: not a regular file"
    # A sibling that is not a regular file is not one OpenCode reads.
    assert outcome["sibling"] == opencode_config.JsoncSiblingRead()


# --- a plain file whose write fails partway ---------------------------------


def test_a_plain_file_whose_write_fails_after_twelve_bytes_is_left_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measurement the issue made: the write takes twelve bytes and then
    the disk is full. The file is as it was, and the error says why."""
    from hostile_files import full_after, temporaries

    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir()
    original = (json.dumps({"theme": "mine", "model": "provider/a-model-of-mine"}, indent=2) + "\n").encode()
    path.write_bytes(original)

    full_after(monkeypatch, 12)
    with pytest.raises(OSError) as raised:
        _write(tmp_path)
    monkeypatch.undo()

    assert raised.value.errno == 28
    assert path.read_bytes() == original
    assert temporaries(path.parent) == []


def test_a_plain_file_that_changed_again_is_left_as_it_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.providers import _harness_files

    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir()
    path.write_text('{"theme": "mine"}\n', encoding="utf-8")
    real = _harness_files.replace_bytes
    edits: list[str] = []

    def meanwhile(target, data, **kwargs):  # type: ignore[no-untyped-def]
        edits.append(f'{{"theme": "theirs {len(edits)}"}}\n')
        path.write_text(edits[-1], encoding="utf-8")
        return real(target, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    with pytest.raises(OSError) as raised:
        _write(tmp_path)
    assert raised.value.strerror == "the file changed after OpenPhysics read it"
    assert len(edits) == 2
    assert path.read_text(encoding="utf-8") == edits[-1]


def test_a_plain_file_that_changed_once_is_read_and_written_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.providers import _harness_files

    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir()
    path.write_text('{"theme": "mine"}\n', encoding="utf-8")
    real = _harness_files.replace_bytes
    calls: list[int] = []

    def meanwhile(target, data, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            path.write_text('{"theme": "theirs"}\n', encoding="utf-8")
        return real(target, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    _write(tmp_path)
    assert len(calls) == 2
    config = _config(tmp_path)
    assert config["theme"] == "theirs" and MCP_SERVER_KEY in config["mcp"]


# --- a JSONC file that changed once under the edit -----------------------------


def _changing_once(monkeypatch: pytest.MonkeyPatch, path: Path, theirs: str) -> list[int]:
    """The JSONC file is rewritten by another program while the first edit's
    temporary file is made, and left alone after that."""
    real_mkstemp = opencode_config.tempfile.mkstemp
    calls: list[int] = []

    def racing(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            path.write_text(theirs, encoding="utf-8")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(opencode_config.tempfile, "mkstemp", racing)
    return calls


def test_a_jsonc_file_that_changed_once_is_written_at_the_second_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _jsonc_project(tmp_path)
    calls = _changing_once(
        monkeypatch, config_path, '{\n  // theirs, just now\n  "theme": "light",\n}\n'
    )
    _write(tmp_path)
    assert len(calls) == 2
    text = config_path.read_text(encoding="utf-8")
    assert "// theirs, just now" in text
    config = opencode_config.read_opencode_config(config_path)
    assert config["theme"] == "light" and MCP_SERVER_KEY in config["mcp"]
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]


def test_the_in_place_rewrite_of_a_jsonc_file_that_changed_once_is_made_at_the_second_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = '{"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}'
    config_path = _jsonc_project(
        tmp_path, '{\n  // mine\n  "theme": "dark",\n  "mcp": {"openphysics": ' + ours + "},\n}\n"
    )
    theirs = config_path.read_text(encoding="utf-8").replace('"dark"', '"light"')
    calls = _changing_once(monkeypatch, config_path, theirs)
    assert opencode_config.rewrite_in_place(config_path, _retire) is True
    assert len(calls) == 2
    config = opencode_config.read_opencode_config(config_path)
    assert config["theme"] == "light" and MCP_SERVER_KEY not in (config.get("mcp") or {})


def test_the_in_place_rewrite_of_a_jsonc_file_that_changed_twice_is_refused_and_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file changes under each of the two tries: the rewrite answers its
    refusal, and nothing else escapes."""
    ours = '{"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}'
    config_path = _jsonc_project(
        tmp_path, '{\n  // mine\n  "theme": "dark",\n  "mcp": {"openphysics": ' + ours + "},\n}\n"
    )
    real_mkstemp = opencode_config.tempfile.mkstemp
    edits: list[str] = []

    def racing(*args, **kwargs):  # type: ignore[no-untyped-def]
        edits.append(config_path.read_text(encoding="utf-8").replace("}\n", f"  // theirs {len(edits)}\n}}\n"))
        config_path.write_text(edits[-1], encoding="utf-8")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(opencode_config.tempfile, "mkstemp", racing)
    with pytest.raises(JsoncEditRefusedError):
        opencode_config.rewrite_in_place(config_path, _retire)
    assert len(edits) == 2
    assert config_path.read_text(encoding="utf-8") == edits[-1]
    assert sorted(path.name for path in config_path.parent.iterdir()) == ["opencode.json"]
