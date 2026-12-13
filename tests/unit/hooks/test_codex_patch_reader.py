"""The written paths of a Codex ``apply_patch`` call, read off its patch.

Codex hands a ``PostToolUse`` hook the patch text under ``tool_input.command``
and no path, so the Codex translator reads the patch's structure to name the
files the call left written (``hooks/_envelopes/codex.py``,
:func:`~openphysics.hooks._envelopes.codex.written_paths`). The envelopes here
take the shape Codex gives a ``PostToolUse`` hook for ``apply_patch``.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from openphysics.hooks._envelopes import codex


def _patch(*body: str) -> str:
    return "\n".join(("*** Begin Patch", *body, "*** End Patch")) + "\n"


def _envelope(command, *, cwd="/proj", event="PostToolUse", **extra) -> dict:
    raw = {
        "session_id": "thread-1",
        "turn_id": "turn-1",
        "agent_id": "agent-A",
        "agent_type": "digester",
        "transcript_path": "/transcripts/rollout.jsonl",
        "cwd": cwd,
        "hook_event_name": event,
        "model": "gpt-test",
        "permission_mode": "default",
        "tool_name": "apply_patch",
        "tool_input": {"command": command},
        "tool_response": "Success. Updated the following files:",
        "tool_use_id": "call-1",
    }
    raw.update(extra)
    if cwd is None:
        raw.pop("cwd")
    return raw


def _paths(command, cwd="/proj") -> tuple[str, ...] | None:
    return codex.written_paths({"command": command}, cwd)


# ---- the operations ------------------------------------------------------------


def test_an_added_file() -> None:
    assert _paths(_patch("*** Add File: notes/a.md", "+line one", "+line two")) == (
        "/proj/notes/a.md",
    )


def test_an_updated_file() -> None:
    patch = _patch("*** Update File: src/x.py", "@@", " keep", "-old", "+new")
    assert _paths(patch) == ("/proj/src/x.py",)


def test_a_renamed_file_by_its_new_path_alone() -> None:
    patch = _patch(
        "*** Update File: old.md", "*** Move to: new.md", "@@", "-a", "+b"
    )
    assert _paths(patch) == ("/proj/new.md",)


def test_a_deleted_file_is_not_named() -> None:
    assert _paths(_patch("*** Delete File: gone.md")) == ()


def test_several_files_in_the_patchs_order() -> None:
    patch = _patch(
        "*** Update File: b.md", "@@", "-x", "+y",
        "*** Add File: a.md", "+a",
        "*** Delete File: c.md",
        "*** Add File: d.md", "+d",
    )
    assert _paths(patch) == ("/proj/b.md", "/proj/a.md", "/proj/d.md")


def test_a_path_named_twice_is_named_once_at_its_first_writing() -> None:
    patch = _patch(
        "*** Add File: a.md", "+a",
        "*** Add File: b.md", "+b",
        "*** Update File: a.md", "@@", "-a", "+aa",
    )
    assert _paths(patch) == ("/proj/a.md", "/proj/b.md")


def test_two_spellings_of_one_file_are_one_path() -> None:
    patch = _patch("*** Add File: a.md", "+a", "*** Update File: ./a.md", "@@", "+b")
    assert _paths(patch) == ("/proj/a.md",)


def test_a_path_written_and_then_deleted_is_not_named() -> None:
    patch = _patch("*** Add File: a.md", "+a", "*** Delete File: a.md")
    assert _paths(patch) == ()


def test_a_path_deleted_and_then_added_is_named() -> None:
    patch = _patch("*** Delete File: a.md", "*** Add File: a.md", "+fresh")
    assert _paths(patch) == ("/proj/a.md",)


def test_a_path_deleted_and_written_again_is_named_at_its_new_writing() -> None:
    patch = _patch(
        "*** Add File: a.md", "+a",
        "*** Add File: b.md", "+b",
        "*** Delete File: a.md",
        "*** Add File: a.md", "+again",
    )
    assert _paths(patch) == ("/proj/b.md", "/proj/a.md")


def test_a_renamed_files_old_path_counts_as_deleted_from_the_rename_on() -> None:
    patch = _patch(
        "*** Add File: a.md", "+a",
        "*** Update File: a.md", "*** Move to: b.md", "@@", "+more",
    )
    assert _paths(patch) == ("/proj/b.md",)


# ---- where a path points -------------------------------------------------------


def test_a_relative_path_under_a_working_directory_below_the_project(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    patch = _patch("*** Add File: notes/a.md", "+a")
    assert _paths(patch, str(project / "sub")) == (
        os.path.realpath(project / "sub" / "notes" / "a.md"),
    )


def test_a_relative_path_that_climbs_with_dot_dot(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    patch = _patch("*** Add File: ../literature/p/note.md", "+a")
    assert _paths(patch, str(project / "sub")) == (
        os.path.realpath(project / "literature" / "p" / "note.md"),
    )


def test_a_path_that_climbs_out_of_the_project_is_named_as_it_resolves(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    patch = _patch("*** Add File: ../outside.md", "+a")
    assert _paths(patch, str(project)) == (os.path.realpath(tmp_path / "outside.md"),)


def test_an_absolute_path_is_normalized(tmp_path: Path) -> None:
    absolute = tmp_path / "x" / ".." / "y.md"
    patch = _patch(f"*** Add File: {absolute}", "+a")
    assert _paths(patch, "/elsewhere") == (os.path.realpath(tmp_path / "y.md"),)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_a_working_directory_that_is_a_link_to_the_project(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project, target_is_directory=True)
    patch = _patch("*** Add File: literature/p/note.md", "+a")
    assert _paths(patch, str(link)) == (
        os.path.realpath(project / "literature" / "p" / "note.md"),
    )


@pytest.mark.skipif(os.name == "nt", reason="a drive letter is absolute there")
def test_a_drive_letter_path_is_joined_as_a_relative_one(tmp_path: Path) -> None:
    patch = _patch("*** Add File: C:/notes/a.md", "+a")
    assert _paths(patch, str(tmp_path)) == (
        os.path.realpath(tmp_path / "C:" / "notes" / "a.md"),
    )


@pytest.mark.parametrize("cwd", [None, "", 7, ["/proj"]], ids=repr)
def test_with_no_working_directory_a_relative_path_stays_as_written(cwd) -> None:
    assert _paths(_patch("*** Add File: notes/../a.md", "+a"), cwd) == (
        "notes/../a.md",
    )


def test_a_path_with_spaces_and_a_header_with_trailing_whitespace() -> None:
    patch = _patch("*** Add File: my notes/a b.md   \t", "+a")
    assert _paths(patch) == ("/proj/my notes/a b.md",)


def test_a_path_holding_a_nul_is_normalized_and_raises_nothing() -> None:
    assert _paths(_patch("*** Add File: /proj/./a\0b.md", "+a")) == ("/proj/a\0b.md",)


# ---- the patch's form ----------------------------------------------------------


def test_lines_that_end_in_a_carriage_return() -> None:
    patch = _patch("*** Add File: a.md", "+a", "*** Update File: b.md", "@@", "+b").replace(
        "\n", "\r\n"
    )
    assert _paths(patch) == ("/proj/a.md", "/proj/b.md")


@pytest.mark.parametrize("opener", ["<<EOF", "<<'EOF'", '<<"EOF"'])
def test_a_here_documents_wrapper(opener: str) -> None:
    command = f"apply_patch {opener}\n" + _patch("*** Add File: a.md", "+a") + "EOF\n"
    assert _paths(command) == ("/proj/a.md",)


def test_an_environment_id_line_after_the_opening() -> None:
    patch = _patch("*** Environment ID: env-1", "*** Add File: a.md", "+a")
    assert _paths(patch) == ("/proj/a.md",)


def test_an_opening_with_whitespace_at_its_ends() -> None:
    command = "  *** Begin Patch \n*** Add File: a.md\n+a\n*** End Patch\n"
    assert _paths(command) == ("/proj/a.md",)


def test_an_indented_header_after_an_added_files_body_is_a_header() -> None:
    patch = _patch("*** Add File: a.md", "+a", "   *** Add File: b.md", "+b")
    assert _paths(patch) == ("/proj/a.md", "/proj/b.md")


def test_an_added_line_that_reads_like_a_header_is_content() -> None:
    patch = _patch("*** Add File: a.md", "+*** Add File: b.md", "+*** Delete File: a.md")
    assert _paths(patch) == ("/proj/a.md",)


@pytest.mark.parametrize(
    "line",
    [" *** Add File: x.md", "+*** Add File: x.md", "-*** Delete File: a.md"],
    ids=["context", "added", "removed"],
)
def test_a_header_inside_an_updates_body_is_a_line_of_the_file(line: str) -> None:
    patch = _patch(
        "*** Add File: a.md", "+a",
        "*** Update File: u.md", "@@", " keep", line, "*** End of File",
    )
    assert _paths(patch) == ("/proj/a.md", "/proj/u.md")


def test_a_header_at_column_zero_ends_an_updates_body() -> None:
    patch = _patch(
        "*** Update File: u.md", "@@", " keep", "", "+new",
        "*** Add File: next.md", "+n",
    )
    assert _paths(patch) == ("/proj/u.md", "/proj/next.md")


def test_a_move_line_after_a_chunk_has_begun_renames_nothing() -> None:
    patch = _patch("*** Update File: u.md", "@@", "+x", "*** Move to: v.md")
    assert _paths(patch) == ("/proj/u.md",)


def test_an_indented_move_line_is_a_line_of_the_file() -> None:
    patch = _patch("*** Update File: u.md", "  *** Move to: v.md", "@@", "+x")
    assert _paths(patch) == ("/proj/u.md",)


def test_a_move_line_after_an_empty_line_renames_nothing() -> None:
    patch = _patch("*** Update File: u.md", "", "*** Move to: v.md", "@@", "+x")
    assert _paths(patch) == ("/proj/u.md",)


def test_a_header_with_no_space_after_its_colon_is_no_header() -> None:
    patch = _patch("*** Add File: a.md", "+a", "*** Add File:b.md", "+b", "*** Update File:c.md")
    assert _paths(patch) == ("/proj/a.md",)


def test_nothing_after_the_close_is_read() -> None:
    command = _patch("*** Add File: a.md", "+a") + "*** Add File: b.md\n+b\n"
    assert _paths(command) == ("/proj/a.md",)


def test_nothing_after_the_close_is_read_where_an_update_comes_last() -> None:
    command = _patch("*** Update File: a.md", "@@", "+x") + "*** Add File: b.md\n+b\n"
    assert _paths(command) == ("/proj/a.md",)


def test_a_large_patch_names_every_file_in_order() -> None:
    names = [f"notes/n{index:04d}.md" for index in range(2000)]
    body = [line for name in names for line in (f"*** Add File: {name}", "+x")]
    assert _paths(_patch(*body)) == tuple(f"/proj/{name}" for name in names)


# ---- where the patch is found --------------------------------------------------


def test_a_patch_under_another_key_than_command() -> None:
    tool_input = {"input": _patch("*** Add File: a.md", "+a"), "note": "x"}
    assert codex.written_paths(tool_input, "/proj") == ("/proj/a.md",)


def test_command_is_tried_first() -> None:
    tool_input = {
        "other": _patch("*** Add File: other.md", "+a"),
        "command": _patch("*** Add File: command.md", "+a"),
    }
    assert codex.written_paths(tool_input, "/proj") == ("/proj/command.md",)


def test_a_tool_input_that_is_a_bare_string() -> None:
    assert codex.written_paths(_patch("*** Add File: a.md", "+a"), "/proj") == (
        "/proj/a.md",
    )


def test_a_command_that_is_a_list_of_strings() -> None:
    command = ["apply_patch", _patch("*** Add File: a.md", "+a")]
    assert codex.written_paths({"command": command}, "/proj") == ("/proj/a.md",)


# ---- inputs that name nothing --------------------------------------------------


@pytest.mark.parametrize(
    "tool_input",
    [None, 7, 1.5, True, [1, 2, 3], {"command": 7}, {"command": "ls -la"}, {}, ""],
    ids=repr,
)
def test_an_input_that_holds_no_patch_names_none(tool_input) -> None:
    assert codex.written_paths(tool_input, "/proj") is None


def test_a_patch_with_no_file_names_none() -> None:
    assert _paths(_patch()) == ()


@pytest.mark.parametrize(
    "header", ["*** Add File:", "*** Add File: ", "*** Update File:   ", "*** Delete File:"]
)
def test_a_header_with_no_path_names_none(header: str) -> None:
    assert _paths(_patch(header, "+a")) == ()


def test_the_reader_answers_every_patch_and_raises_for_none() -> None:
    """Patches built from the grammar's pieces at random, and the pieces'
    near misses: every one is answered with a tuple of strings."""
    pieces = [
        "*** Begin Patch", "*** End Patch", "*** Add File: a.md", "*** Add File:",
        "*** Update File: b.md", "*** Delete File: a.md", "*** Move to: c.md",
        "*** Move to:", "*** End of File", "*** Environment ID: e", "@@", "+x",
        "-y", " z", "", "   *** Add File: d.md", "\r", "\0", "***", "+", "EOF",
        "*** Add File:x", "*** Update File: ../../e.md", "*** Add File: /abs/f.md",
    ]
    generator = random.Random(20261118)
    for _ in range(500):
        lines = ["*** Begin Patch"] + [
            generator.choice(pieces) for _ in range(generator.randrange(0, 30))
        ]
        for cwd in ("/proj", None):
            answer = codex.written_paths({"command": "\n".join(lines)}, cwd)
            assert isinstance(answer, tuple)
            assert all(isinstance(path, str) and path for path in answer)


# ---- the envelope --------------------------------------------------------------


def test_the_envelope_carries_every_written_path_and_the_first_as_file_path() -> None:
    envelope = codex.translate(
        _envelope(_patch("*** Add File: a.md", "+a", "*** Update File: b.md", "@@", "+b"))
    )
    assert envelope.event == "PostToolUse"
    assert envelope.tool_name == "apply_patch"
    assert envelope.file_paths == ("/proj/a.md", "/proj/b.md")
    assert envelope.file_path == "/proj/a.md"
    assert envelope.subagent_session_id == "agent-A"
    assert envelope.cwd == "/proj"


def test_an_envelope_with_no_cwd_keeps_relative_paths() -> None:
    envelope = codex.translate(_envelope(_patch("*** Add File: a.md", "+a"), cwd=None))
    assert envelope.file_paths == ("a.md",)


def test_an_envelope_that_carries_file_path_reads_as_before() -> None:
    raw = _envelope(_patch("*** Add File: a.md", "+a"))
    raw["tool_name"] = "Write"
    raw["tool_input"] = {"file_path": "notes/x.md", "command": raw["tool_input"]["command"]}
    envelope = codex.translate(raw)
    assert envelope.file_path == "notes/x.md"
    assert envelope.file_paths == ()


def test_a_pre_tool_use_envelope_fills_no_path() -> None:
    envelope = codex.translate(
        _envelope(_patch("*** Add File: a.md", "+a"), event="PreToolUse")
    )
    assert envelope.file_path is None
    assert envelope.file_paths == ()


def test_a_patch_that_only_deletes_fills_no_path() -> None:
    envelope = codex.translate(_envelope(_patch("*** Delete File: a.md")))
    assert envelope.file_path is None
    assert envelope.file_paths == ()


# ---- an event that could not be read -------------------------------------------


@pytest.mark.parametrize(
    "tool_input",
    [{"command": "ls -la"}, {}, None, 7, "the input's own text"],
    ids=repr,
)
def test_an_input_with_neither_a_path_nor_a_patch_carries_the_reason(tool_input) -> None:
    raw = _envelope("unused")
    raw["tool_input"] = tool_input
    envelope = codex.translate(raw)
    assert envelope.file_paths == ()
    assert envelope.unread_reason is not None
    assert "apply_patch" in envelope.unread_reason
    assert "ls -la" not in envelope.unread_reason
    assert "the input's own text" not in envelope.unread_reason


@pytest.mark.parametrize(
    "raw",
    [
        _envelope(_patch("*** Delete File: a.md")),
        _envelope(_patch()),
        _envelope("ls -la", event="PreToolUse"),
        {**_envelope("unused"), "tool_name": "Write", "tool_input": {"file_path": "a.md"}},
    ],
    ids=["only-deletes", "no-file", "pre-tool-use", "file-path"],
)
def test_an_event_that_was_read_carries_no_reason(raw: dict) -> None:
    assert codex.translate(raw).unread_reason is None
