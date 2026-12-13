"""No adapter module opens a harness file, or tests one for presence, but
through the harness-file module (`providers/_harness_files.py`).

Every module under `providers/` and `adapters/` is read, but the modules
listed in `_MODULES_WITHOUT_HARNESS_FILES`, and a call by one of the names in
`_NAMES` — the reads, the writes, `open`, the presence tests, the stats and
the questions about a link, as a method, as a function of `os` or `os.path`,
or by its bare name — fails the gate unless it goes through the harness-file
module or is listed in
`_LISTED_CALLS` by its module and function, with the reason. A listed call
that is no longer there fails it too, so the list stays the tree's.

The gate reads names: a call through an alias or `getattr` is not one it can
see.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

import openphysics

_PACKAGE = Path(openphysics.__file__).resolve().parent

_NAMES = frozenset(
    {
        "read_text",
        "read_bytes",
        "write_text",
        "write_bytes",
        "open",
        "exists",
        "is_file",
        "is_dir",
        "isfile",
        "isdir",
        "lexists",
        "stat",
        "lstat",
        "islink",
        "is_symlink",
        "isjunction",
        "samefile",
    }
)

#: The harness-file module itself, and the name the adapters call it by.
_MODULE = "providers/_harness_files.py"
_MODULE_NAME = "_harness_files"

#: Modules that touch no harness file, with the reason.
_MODULES_WITHOUT_HARNESS_FILES: dict[str, str] = {
    "providers/base.py": "the adapter base class: its reads are of transcripts",
    "providers/codex_rollouts.py": "the Codex rollout reader: transcripts under the Codex home",
    "providers/opencode/v2/transcripts.py": (
        "the OpenCode 2 session reader: OpenCode's database"
    ),
    "providers/opencode/probe.py": "the guarded OpenCode subcommands and OpenCode's database",
}

_TRANSCRIPT = "a transcript under the harness's own home, not a harness file"
_EDITOR_WRITE = (
    "the editor's own write path: its dry run, the access check, the write and the "
    "read that verifies it"
)
_EDITOR_SIZE = (
    "the editor's size test ahead of its read through the harness-file module, "
    "answering a file it cannot stat with the editor's own refusal"
)
_DATABASE = "OpenCode's session database, not a harness file"
_PLUGIN = "the OpenCode plugin inside the installed OpenPhysics package, not a harness file"
_DISMISSALS = "OpenPhysics's own dismissal record, .openphysics/coexistence_dismissals.json"

#: The calls on a path that is no harness file in a module that also touches
#: one, and the two editors' own write path: (module, function, name) to how
#: many such calls there are, and the reason.
_LISTED_CALLS: dict[tuple[str, str, str], tuple[int, str]] = {
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter.discover_transcripts", "exists"): (1, _TRANSCRIPT),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter.parse_transcript", "exists"): (1, _TRANSCRIPT),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter.parse_transcript_incrementally", "exists"): (1, _TRANSCRIPT),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter._parse_transcript_path", "read_text"): (1, _TRANSCRIPT),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter._parse_transcript_lines", "exists"): (
        1,
        "a subagent transcript's metadata file beside the transcript, not a harness file",
    ),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter._parse_transcript_lines", "read_text"): (
        1,
        "a subagent transcript's metadata file beside the transcript, not a harness file",
    ),
    ("providers/codex.py", "CodexAdapter.discover_transcripts", "exists"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter._resolve_codex_project_root", "is_dir"): (
        1,
        "the working directory a Codex session recorded, not a harness file",
    ),
    ("providers/codex.py", "CodexAdapter._resolve_codex_project_root", "exists"): (
        1,
        "a project-root marker above a session's working directory, not a harness file",
    ),
    ("providers/codex.py", "CodexAdapter._resolve_codex_project_root", "is_symlink"): (
        1,
        "a project-root marker above a session's working directory, not a harness file",
    ),
    ("providers/codex.py", "CodexAdapter._same_path", "samefile"): (
        1,
        "two project roots a transcript's membership compares, not harness files",
    ),
    ("providers/codex.py", "CodexAdapter.parse_transcript", "exists"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter.parse_transcript_incrementally", "exists"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter._routing_checks", "exists"): (
        1,
        "the project root a routing entry names, not a harness file",
    ),
    ("providers/codex.py", "CodexAdapter._resolve_source_id", "exists"): (1, _TRANSCRIPT),
    ("providers/claude_code/adapter.py", "ClaudeCodeAdapter.parse_transcript_incrementally", "stat"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter._full_transcript_lines", "stat"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter._immutable_source_header", "stat"): (1, _TRANSCRIPT),
    ("providers/codex.py", "CodexAdapter.parse_transcript_incrementally", "stat"): (1, _TRANSCRIPT),
    ("providers/codex_toml.py", "_read", "stat"): (1, _EDITOR_SIZE),
    ("providers/codex_toml.py", "_write", "stat"): (1, _EDITOR_WRITE),
    ("providers/codex_toml.py", "_check_access", "exists"): (1, _EDITOR_WRITE),
    ("providers/codex_toml.py", "_check_access", "is_dir"): (1, _EDITOR_WRITE),
    ("providers/codex_toml.py", "_current_bytes", "read_bytes"): (1, _EDITOR_WRITE),
    ("providers/codex_toml.py", "_write", "open"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_write_in_place", "read_bytes"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_write_in_place", "stat"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_standing_directory", "stat"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_creatable", "lexists"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_directory_in_place", "lexists"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_link_target_creatable", "lexists"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_resolvable", "stat"): (1, _EDITOR_WRITE),
    ("providers/opencode/config.py", "_resolvable", "islink"): (1, _EDITOR_WRITE),
    ("providers/opencode/hooks_settings.py", "interpreter_resolves", "isfile"): (
        1,
        "the interpreter a plugin entry names, not a harness file",
    ),
    ("providers/opencode/transcripts.py", "gated_discovery", "exists"): (1, _DATABASE),
    ("providers/opencode/transcripts.py", "parse_transcript", "exists"): (1, _DATABASE),
    ("providers/opencode/transcripts.py", "parse_transcript_incrementally", "exists"): (1, _DATABASE),
    ("providers/opencode/transcripts.py", "_same_path", "samefile"): (
        1,
        "two project directories a session's membership compares, not harness files",
    ),
    ("providers/opencode/transcripts.py", "_stat_entry", "stat"): (
        1,
        "OpenCode's session database or its -wal sidecar, for the change gate; not a harness file",
    ),
    ("providers/opencode/transcripts.py", "database_source_stats", "stat"): (
        2,
        "a transcript source of the file kind, and OpenCode's session database; not a harness file",
    ),
    ("providers/opencode/hooks_settings.py", "plugin_registration", "is_file"): (3, _PLUGIN),
    ("providers/opencode/v2/hooks_settings.py", "plugin_registration", "is_file"): (3, _PLUGIN),
    ("providers/opencode/readiness.py", "load_dismissals", "read_text"): (1, _DISMISSALS),
    ("providers/opencode/readiness.py", "store_dismissals", "read_text"): (1, _DISMISSALS),
    ("providers/opencode/readiness.py", "store_dismissals", "write_text"): (1, _DISMISSALS),
}


def _sources() -> dict[str, str]:
    """Every module under ``providers/`` and ``adapters/``, by its path."""
    return {
        path.relative_to(_PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for directory in ("providers", "adapters")
        for path in sorted((_PACKAGE / directory).rglob("*.py"))
    }


def _calls(module: str, source: str) -> Counter[tuple[str, str, str]]:
    """The calls of the gate's names in ``source`` that do not go through the
    harness-file module, by (module, function, name)."""
    found: Counter[tuple[str, str, str]] = Counter()
    scope: list[str] = []

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.AST) -> None:
            scope.append(node.name)  # type: ignore[attr-defined]
            self.generic_visit(node)
            scope.pop()

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Call(self, node: ast.Call) -> None:
            function = node.func
            if isinstance(function, ast.Attribute):
                name = function.attr
                through_module = (
                    isinstance(function.value, ast.Name) and function.value.id == _MODULE_NAME
                )
            elif isinstance(function, ast.Name):
                name, through_module = function.id, False
            else:
                name, through_module = None, False
            if name in _NAMES and not through_module:
                found[(module, ".".join(scope), name)] += 1
            self.generic_visit(node)

    Visitor().visit(ast.parse(source))
    return found


def _violations(sources: dict[str, str]) -> list[str]:
    """What the gate fails on: an unlisted call, and a listed call that is
    not there as listed."""
    found: Counter[tuple[str, str, str]] = Counter()
    for module, source in sources.items():
        if module == _MODULE or module in _MODULES_WITHOUT_HARNESS_FILES:
            continue
        found.update(_calls(module, source))
    problems = []
    for key, count in sorted(found.items()):
        listed = _LISTED_CALLS.get(key, (0, ""))[0]
        if count != listed:
            problems.append(f"{key}: {count} call(s), {listed} listed")
    for key, (count, _reason) in sorted(_LISTED_CALLS.items()):
        if key not in found:
            problems.append(f"{key}: listed with {count} call(s), none found")
    return problems


def test_no_adapter_module_reads_writes_or_tests_a_harness_file_but_through_the_module() -> None:
    assert _violations(_sources()) == []


def test_every_listed_module_and_call_has_a_reason() -> None:
    sources = _sources()
    for module, reason in _MODULES_WITHOUT_HARNESS_FILES.items():
        assert module in sources and reason
    for (module, _function, _name), (count, reason) in _LISTED_CALLS.items():
        assert module in sources and count > 0 and reason


def _put_back(sources: dict[str, str], module: str, old: str, new: str) -> dict[str, str]:
    changed = dict(sources)
    assert old in changed[module], (module, old)
    changed[module] = changed[module].replace(old, new, 1)
    return changed


#: One raw call put back where a call through the harness-file module stands,
#: for every name the gate reads: (module, the text there, the raw spelling put
#: back, the function it sits in, the name).
_PUT_BACKS: list[tuple[str, str, str, str, str]] = [
    (
        "providers/root_guidance.py",
        "body = _harness_files.read_text(staging_path)",
        'body = staging_path.read_text(encoding="utf-8")',
        "read_previous_staged_body",
        "read_text",
    ),
    (
        "providers/opencode/config.py",
        "    data = _harness_files.read_bytes(path)\n    if isinstance(data, _harness_files.Cannot):\n"
        "        # An unreadable file",
        "    data = path.read_bytes()\n    if isinstance(data, _harness_files.Cannot):\n"
        "        # An unreadable file",
        "read_opencode_config_text",
        "read_bytes",
    ),
    (
        "providers/codex.py",
        "        _harness_files.write_text_or_raise(staging_path, agents_md_body)",
        "        staging_path.write_text(agents_md_body)",
        "CodexAdapter.render_skill_artifacts",
        "write_text",
    ),
    (
        "providers/claude_code/adapter.py",
        "    cannot = _harness_files.write_bytes(path, encoded)",
        "    cannot = path.write_bytes(encoded)",
        "_write_if_changed",
        "write_bytes",
    ),
    (
        "providers/codex.py",
        "        text = _harness_files.read_text(root_agents)",
        "        text = root_agents.open().read()",
        "CodexAdapter._root_guidance_check",
        "open",
    ),
    (
        "providers/codex.py",
        "        found = _harness_files.kind(override)",
        "        found = override.exists()",
        "CodexAdapter._root_guidance_check",
        "exists",
    ),
    (
        "providers/opencode/render.py",
        "if _harness_files.kind(candidate).kind in (",
        "if candidate.is_file() or _harness_files.kind(candidate).kind in (",
        "root_guidance_target",
        "is_file",
    ),
    (
        "providers/claude_code/adapter.py",
        "            if not _harness_files.kind(agents_dir).is_dir:",
        "            if not agents_dir.is_dir():",
        "ClaudeCodeAdapter.render_skill_artifacts",
        "is_dir",
    ),
    (
        "providers/opencode/config.py",
        "    found = _harness_files.kind(path)\n    if found.error is not None:\n"
        "        return JsoncSiblingRead(",
        "    found = os.path.isfile(path)\n    if found.error is not None:\n"
        "        return JsoncSiblingRead(",
        "read_jsonc_sibling",
        "isfile",
    ),
    (
        "providers/codex.py",
        "        found = _harness_files.kind(skills_dir)",
        "        found = os.path.isdir(skills_dir)",
        "CodexAdapter._skill_discovery_check",
        "isdir",
    ),
    (
        "providers/claude_code/hooks_settings.py",
        "    if _harness_files.kind(settings_path).kind == _harness_files.ABSENT:",
        "    if not os.path.lexists(settings_path):",
        "remove_openphysics_hook_entries",
        "lexists",
    ),
    (
        "providers/_retire.py",
        "            found = _harness_files.kind(artifact.path)",
        "            found = os.stat(artifact.path)",
        "retire_previous_harness",
        "stat",
    ),
    (
        "providers/opencode/adapter.py",
        "        if not _harness_files.kind(directory).is_dir:",
        "        if not directory.lstat():",
        "OpenCodeAdapter._sweep_stale",
        "lstat",
    ),
    (
        "providers/_retire.py",
        "            if _harness_files.is_link(artifact.path):",
        "            if os.path.islink(artifact.path):",
        "retire_previous_harness",
        "islink",
    ),
    (
        "providers/opencode/adapter.py",
        "            if _harness_files.is_link(stale):",
        "            if stale.is_symlink():",
        "OpenCodeAdapter._sweep_stale",
        "is_symlink",
    ),
    (
        "providers/codex.py",
        "                if _harness_files.is_link(entry):",
        "                if os.path.isjunction(entry):",
        "CodexAdapter.render_skill_artifacts",
        "isjunction",
    ),
    (
        "providers/codex.py",
        "            if not any(_harness_files.same_file(path, named) for named in changed_files):",
        "            if not any(os.path.samefile(path, named) for named in changed_files):",
        "CodexAdapter._write_mcp_routing.wrote",
        "samefile",
    ),
]


def test_every_name_the_gate_reads_has_a_put_back() -> None:
    assert {name for *_rest, name in _PUT_BACKS} == _NAMES


@pytest.mark.parametrize(
    ("module", "old", "new", "function", "name"),
    _PUT_BACKS,
    ids=[put_back[-1] for put_back in _PUT_BACKS],
)
def test_the_gate_fails_on_one_raw_call_put_back(
    module: str, old: str, new: str, function: str, name: str
) -> None:
    sources = _put_back(_sources(), module, old, new)
    assert _violations(sources) == [
        f"('{module}', '{function}', '{name}'): 1 call(s), 0 listed"
    ]


def test_the_gate_fails_on_a_raw_call_by_its_bare_name() -> None:
    sources = _put_back(
        _sources(),
        "providers/claude_code/adapter.py",
        "        text = _harness_files.read_text(claude_md_path)",
        "        text = open(claude_md_path).read()",
    )
    assert _violations(sources) == [
        "('providers/claude_code/adapter.py', 'ClaudeCodeAdapter._root_guidance_check', 'open'): "
        "1 call(s), 0 listed"
    ]


def test_the_gate_fails_on_a_raw_call_in_adapters() -> None:
    sources = _put_back(
        _sources(),
        "adapters/generate.py",
        "    return _harness_files.file_hash(path)",
        "    return path.read_bytes()",
    )
    assert _violations(sources) == [
        "('adapters/generate.py', '_file_hash', 'read_bytes'): 1 call(s), 0 listed"
    ]


def test_the_gate_fails_on_a_listed_call_that_is_no_longer_there() -> None:
    sources = _put_back(
        _sources(),
        "providers/codex_toml.py",
        "    while not os.path.exists(ancestor) and ancestor.parent != ancestor:",
        "    while not _harness_files.kind(ancestor).exists and ancestor.parent != ancestor:",
    )
    assert _violations(sources) == [
        "('providers/codex_toml.py', '_check_access', 'exists'): listed with 1 call(s), "
        "none found"
    ]


def test_the_gate_fails_on_fewer_calls_than_listed() -> None:
    sources = _put_back(
        _sources(),
        "providers/opencode/transcripts.py",
        "            identity = database.stat()",
        "            identity = None",
    )
    assert _violations(sources) == [
        "('providers/opencode/transcripts.py', 'database_source_stats', 'stat'): "
        "1 call(s), 2 listed"
    ]
