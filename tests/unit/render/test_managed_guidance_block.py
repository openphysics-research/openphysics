"""The shared managed-guidance-block machinery: the marker scan and the merge,
and the adapters that write the region through it.

Two adapters write the composed guidance between the same markers, into a file
the user also owns. Everything that keeps that safe lives in
``providers/root_guidance.py`` and is pinned here once, rather than twice from
each adapter's own module: what counts as a block (and what is merely prose that
looks like one) and what a merge is allowed to remove.

The corruption cases are the point. A managed block can lose its footer — a
crashed write, a hand edit, a merge that duplicated half of it — and the file
must then survive every later recompose with nothing deleted that was not
between one header and its own footer.
"""

from __future__ import annotations

import copy
import stat
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER as FOOTER,
)
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_HEADER as HEADER,
)
from openphysics.providers.root_guidance import (
    extract_managed_guidance,
    managed_block_bodies,
    render_managed_guidance,
)


def _block(body: str) -> str:
    return f"{HEADER}\n{body}\n{FOOTER}"


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [member for member in config["staff"] if member.get("slot") == "main"]
    return staff, config["capabilities"]


# --- what counts as a block ------------------------------------------------


def test_a_well_formed_block_is_found() -> None:
    assert managed_block_bodies(
        f"prose\n\n{_block('body')}\n", HEADER, FOOTER
    ) == ["body"]


def test_a_header_with_no_footer_is_prose_not_a_block() -> None:
    text = f"prose\n\n{HEADER}\nstale body with no footer\n"
    assert managed_block_bodies(text, HEADER, FOOTER) == []
    assert extract_managed_guidance(text) is None


def test_an_orphaned_header_never_borrows_the_next_blocks_footer() -> None:
    """The scan resumes past an orphaned header rather than pairing it with a
    footer further down — which is what would swallow everything between."""
    text = f"{HEADER}\norphaned\n\n{_block('the real block')}\n"
    assert managed_block_bodies(text, HEADER, FOOTER) == ["the real block"]


# --- the merge, under corruption -------------------------------------------


def test_a_lost_footer_survives_two_recomposes_with_nothing_deleted() -> None:
    """The defect this pins: pass one preserved the orphan, pass two used to
    pair it with the fresh block's footer and delete everything between."""
    corrupted = (
        f"before prose\n\n{HEADER}\nstale body with no footer\nmore stale stuff\n"
    )

    first = render_managed_guidance(corrupted, "NEW BODY")
    assert "more stale stuff" in first
    assert "before prose" in first

    second = render_managed_guidance(first, "NEW BODY 2")
    assert "more stale stuff" in second, "the orphaned content was deleted"
    assert "before prose" in second
    assert extract_managed_guidance(second) == "NEW BODY 2"

    # And it settles: a third pass changes nothing.
    assert render_managed_guidance(second, "NEW BODY 2") == second


def test_a_file_already_carrying_this_body_comes_back_byte_identical() -> None:
    """The block is identified by its content, not its position: a recompose
    that produces the same body changes nothing, wherever the block sits."""
    existing = (
        f"# notes\n\nan illustration:\n\n```\n{_block('EXAMPLE')}\n```\n\n"
        f"## the real one\n\n{_block('LIVE BODY')}\n\ntail\n"
    )
    assert render_managed_guidance(existing, "LIVE BODY") == existing


def test_the_previous_staged_body_picks_the_block_this_adapter_installed() -> None:
    """A user who quotes the marker text as documentation above the real block
    keeps their words: the new body goes into the block carrying what the last
    compose staged, wherever in the file that is — not into the first pair."""
    existing = (
        f"# notes\n\nan illustration:\n\n```\n{_block('EXAMPLE')}\n```\n\n"
        f"## the real one\n\n{_block('PREVIOUS BODY')}\n\ntail\n"
    )
    merged = render_managed_guidance(
        existing, "NEXT BODY", previous_body="PREVIOUS BODY\n"
    )

    assert "EXAMPLE" in merged, "the user's illustration was overwritten"
    assert "PREVIOUS BODY" not in merged, "the real block was left stale"
    assert merged.count(HEADER) == 2, "a block was moved or collapsed away"
    # Everything outside the one replaced body is byte-identical.
    assert merged.replace("NEXT BODY", "PREVIOUS BODY") == existing
    for prose in ("# notes", "## the real one", "tail", "```"):
        assert prose in merged


def test_without_a_previous_body_the_first_block_is_the_target() -> None:
    """A fresh clone has no staging copy to read, so there is nothing to
    recognize the installed block by and the first well-formed block is it."""
    existing = f"{_block('FIRST')}\n\n{_block('SECOND')}\n"
    merged = render_managed_guidance(existing, "NEXT BODY", previous_body=None)

    assert "SECOND" in merged
    assert "FIRST" not in merged
    assert merged.replace("NEXT BODY", "FIRST") == existing


def test_a_previous_body_matching_nothing_falls_back_to_the_first_block() -> None:
    existing = f"{_block('FIRST')}\n\n{_block('SECOND')}\n"
    merged = render_managed_guidance(
        existing, "NEXT BODY", previous_body="NOT IN THIS FILE"
    )
    assert "SECOND" in merged and "FIRST" not in merged


def test_a_body_already_present_wins_over_the_previous_body() -> None:
    """Rule 1 comes first: a file already carrying the new body is current, and
    is left alone even when a different block carries the previous one."""
    existing = f"{_block('PREVIOUS BODY')}\n\n{_block('NEXT BODY')}\n"
    assert (
        render_managed_guidance(
            existing, "NEXT BODY", previous_body="PREVIOUS BODY"
        )
        == existing
    )


def test_the_merge_settles_after_one_pass(tmp_path: Path) -> None:
    """Three passes: the second changes nothing the first did not, and the
    third is byte-identical to the second."""
    existing = f"pre\n\n{_block('old')}\n\nmid\n\n{_block('older')}\n\npost\n"
    first = render_managed_guidance(existing, "BODY")
    second = render_managed_guidance(first, "BODY")
    third = render_managed_guidance(second, "BODY")
    assert first == second == third


def test_prose_that_merely_mentions_the_footer_is_not_a_boundary() -> None:
    existing = f"a user note about {FOOTER} in prose\n"
    merged = render_managed_guidance(existing, "BODY")
    assert "a user note about" in merged
    assert extract_managed_guidance(merged) == "BODY"


# --- the adapters that write through it ------------------------------------


def test_claude_codes_managed_import_is_written_through_a_symlink(
    tmp_path: Path,
) -> None:
    """``proj/CLAUDE.md -> ../dotfiles/CLAUDE.md``: the import line lands in
    the file the link leads to, the link stays, and the row reads it there."""
    from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
    from openphysics.providers.claude_code.setup_actions import has_openphysics_import

    project = tmp_path / "proj"
    project.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    external = dotfiles / "CLAUDE.md"
    external.write_text("# my dotfiles rules\n", encoding="utf-8")
    (project / "CLAUDE.md").symlink_to(Path("..") / "dotfiles" / "CLAUDE.md")

    staff, capabilities = _staff()
    result = regenerate(
        project, staff=staff, capabilities=capabilities, harnesses=("claude_code",)
    )

    text = external.read_text(encoding="utf-8")
    assert text.startswith("# my dotfiles rules\n")
    assert has_openphysics_import(text)
    assert (project / "CLAUDE.md").is_symlink()
    assert not any(
        t.target_id == "claude_code.root_guidance"
        for t in result.per_harness["claude_code"].targets
    )
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    check = next(
        c for c in adapter.readiness_checks(project) if c.id == "root_guidance"
    )
    assert check.status == "ready"


@pytest.mark.parametrize("harness", ["opencode", "codex"])
def test_an_unwritable_root_file_degrades_instead_of_raising(
    tmp_path: Path, harness: str
) -> None:
    """A file the daemon cannot write is a condition to report, not one that
    costs the rest of the render."""
    import os

    if os.geteuid() == 0:
        pytest.skip("root ignores the file mode this test depends on")

    agents = tmp_path / "AGENTS.md"
    agents.write_text("# mine\n", encoding="utf-8")
    agents.chmod(0o444)
    try:
        staff, capabilities = _staff()
        result = regenerate(
            tmp_path, staff=staff, capabilities=capabilities, harnesses=(harness,)
        )
    finally:
        agents.chmod(stat.S_IRWXU)

    assert agents.read_text(encoding="utf-8") == "# mine\n"
    target = next(
        t
        for t in result.per_harness[harness].targets
        if t.target_id == f"{harness}.root_guidance"
    )
    assert target.write_policy == "manual"
    assert "could not be written" in target.compatibility_notes[0]
    # The staging copy still landed: the rest of the render is unaffected.
    assert any(
        t.artifact_kind == "root_guidance_staging"
        for t in result.per_harness[harness].targets
    )


@pytest.mark.parametrize(
    ("harness", "staged_name"),
    [("opencode", "root_guidance.md"), ("codex", "AGENTS.md")],
)
def test_a_compose_updates_the_installed_block_not_the_users_illustration(
    tmp_path: Path, harness: str, staged_name: str
) -> None:
    """End to end: the adapter has to read the staging copy *before* it
    overwrites it, or there is nothing left to recognize the installed block by.

    The state under test is what a changed composition leaves behind: the
    staging copy and the installed block both hold the previous body, and the
    user has since quoted the markers above it.
    """
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=(harness,))
    staging = (
        tmp_path / ".openphysics" / "generated" / harness / staged_name
    )
    staging.write_text("OLD BODY\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        f"# my notes\n\nwhat it looks like:\n\n```\n{_block('EXAMPLE')}\n```\n\n"
        f"## the real one\n\n{_block('OLD BODY')}\n\ntail\n",
        encoding="utf-8",
    )

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=(harness,))

    installed = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "EXAMPLE" in installed, "the user's illustration was overwritten"
    assert "OLD BODY" not in installed, "the installed block was left stale"
    assert staging.read_text(encoding="utf-8").strip() in installed
    assert installed.count(HEADER) == 2
    assert "# my notes" in installed and "tail" in installed


# --- line endings, and the writes that are not made --------------------------

import os  # noqa: E402

from hostile_files import ROOT, full_after  # noqa: E402

from openphysics.providers import _retire  # noqa: E402
from openphysics.providers.claude_code.setup_actions import (  # noqa: E402
    OPENPHYSICS_CLAUDE_MD_IMPORT,
    _OPENPHYSICS_IMPORT_BLOCK_FOOTER,
    _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    ensure_claude_md_import,
)
from openphysics.providers.root_guidance import managed_block_spans  # noqa: E402

#: Prose in each line ending: every line ``\r\n``, every line a lone ``\r``,
#: and a mixed file most of whose lines end in ``\r\n``.
_PROSE = {
    "crlf": ("# Mine\r\n\r\nkeep these rules\r\n", "\r\n"),
    "lone_cr": ("# Mine\r\rkeep these rules\r", "\r"),
    "mixed": ("# Mine\r\n\r\nrule one\nrule two\r\nrule three\r\n", "\r\n"),
}

_HARNESSES = [
    "codex",
    "opencode",
    pytest.param("opencode2", marks=pytest.mark.opencode_major(2)),
]


def _compose(project: Path, harness: str):
    staff, capabilities = _staff()
    return regenerate(
        project,
        staff=staff,
        capabilities=capabilities,
        harnesses=("opencode" if harness == "opencode2" else harness,),
    )


def _root_target(result, harness: str):
    name = "opencode" if harness == "opencode2" else harness
    return next(
        t for t in result.per_harness[name].targets if t.target_id == f"{name}.root_guidance"
    )


def _staged_body(project: Path, harness: str) -> str:
    if harness == "codex":
        staging = project / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    else:
        staging = project / ".openphysics" / "generated" / "opencode" / "root_guidance.md"
    return staging.read_text(encoding="utf-8")


def _block_in(body: str, ending: str) -> bytes:
    return _block(body.rstrip()).replace("\n", ending).encode("utf-8")


def _lacking(text: str) -> int:
    """How many line endings a blank line before an appended block lacks."""
    import re

    trailing = re.search(r"(?:\r\n|\n|\r)*\Z", text)
    assert trailing is not None
    return max(0, 2 - len(re.findall(r"\r\n|\n|\r", trailing.group())))


def test_the_line_ending_is_the_one_most_lines_end_in() -> None:
    from openphysics.providers.root_guidance import line_ending

    assert line_ending("a\r\nb\r\nc\n") == "\r\n"
    assert line_ending("a\rb\rc\r\n") == "\r"
    assert line_ending("a\nb\r\n") == "\n"  # the first found among equals
    assert line_ending("a\r\nb\n") == "\r\n"
    assert line_ending("no line ending") == "\n"


@pytest.mark.parametrize("harness", _HARNESSES)
@pytest.mark.parametrize("style", sorted(_PROSE))
def test_an_appended_block_keeps_every_byte_of_the_file_and_takes_its_line_ending(
    tmp_path: Path, harness: str, style: str
) -> None:
    prose, ending = _PROSE[style]
    agents = tmp_path / "AGENTS.md"
    agents.write_bytes(prose.encode("utf-8"))

    _compose(tmp_path, harness)

    after = agents.read_bytes()
    block = _block_in(_staged_body(tmp_path, harness), ending)
    assert after == (prose + ending * _lacking(prose)).encode("utf-8") + block + ending.encode()


@pytest.mark.parametrize("harness", _HARNESSES)
@pytest.mark.parametrize("style", sorted(_PROSE))
def test_a_replaced_block_keeps_every_byte_around_it_and_takes_the_files_line_ending(
    tmp_path: Path, harness: str, style: str
) -> None:
    prose, ending = _PROSE[style]
    _compose(tmp_path, harness)
    body = _staged_body(tmp_path, harness)
    agents = tmp_path / "AGENTS.md"
    before = prose.encode("utf-8") + _block_in("AN EARLIER\nBODY", ending)
    after_block = (ending + ending + "tail" + ending).encode("utf-8")
    agents.write_bytes(before + after_block)

    _compose(tmp_path, harness)

    assert agents.read_bytes() == (
        prose.encode("utf-8") + _block_in(body, ending) + after_block
    )


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_file_with_four_trailing_newlines_keeps_them(tmp_path: Path, harness: str) -> None:
    agents = tmp_path / "AGENTS.md"
    agents.write_bytes(b"# Mine\n\n\n\n")
    _compose(tmp_path, harness)
    assert agents.read_bytes() == (
        b"# Mine\n\n\n\n" + _block_in(_staged_body(tmp_path, harness), "\n") + b"\n"
    )


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_second_compose_leaves_the_bytes_and_the_modification_time(
    tmp_path: Path, harness: str
) -> None:
    _compose(tmp_path, harness)
    agents = tmp_path / "AGENTS.md"
    os.utime(agents, ns=(1_000_000_000, 1_000_000_000))
    before = agents.stat()
    data = agents.read_bytes()

    _compose(tmp_path, harness)

    after = agents.stat()
    assert agents.read_bytes() == data
    assert (after.st_mtime_ns, after.st_ino) == (before.st_mtime_ns, before.st_ino)


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_read_only_file_that_holds_the_region_is_a_merge_target(
    tmp_path: Path, harness: str
) -> None:
    if ROOT:
        pytest.skip("root ignores the file mode this test depends on")
    _compose(tmp_path, harness)
    agents = tmp_path / "AGENTS.md"
    data = agents.read_bytes()
    agents.chmod(0o444)
    try:
        result = _compose(tmp_path, harness)
    finally:
        agents.chmod(stat.S_IRWXU)
    target = _root_target(result, harness)
    assert target.write_policy == "merge"
    assert agents.read_bytes() == data


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_block_turned_to_crlf_by_hand_is_current(tmp_path: Path, harness: str) -> None:
    _compose(tmp_path, harness)
    agents = tmp_path / "AGENTS.md"
    text = agents.read_text(encoding="utf-8")
    start, end = managed_block_spans(text, HEADER, FOOTER)[0]
    edited = (text[:start] + text[start:end].replace("\n", "\r\n") + text[end:]).encode("utf-8")
    agents.write_bytes(edited)
    os.utime(agents, ns=(1_000_000_000, 1_000_000_000))

    _compose(tmp_path, harness)

    assert agents.read_bytes() == edited
    assert agents.stat().st_mtime_ns == 1_000_000_000


def test_a_block_turned_to_crlf_by_hand_is_current_and_the_previous_bodys() -> None:
    body = "line one\nline two"
    crlf = _block(body).replace("\n", "\r\n")
    current = f"prose\n\n{crlf}\n"
    assert render_managed_guidance(current, body) == current
    quoted = f"prose\n\n{_block('EXAMPLE')}\n\nreal:\n\n{crlf}\n"
    merged = render_managed_guidance(quoted, "the next\nbody", previous_body=body)
    assert merged == f"prose\n\n{_block('EXAMPLE')}\n\nreal:\n\n{_block('the next' + chr(10) + 'body')}\n"


def _writer_adapter(tmp_path: Path, harness: str):
    if harness == "codex":
        from openphysics.providers.codex import CodexAdapter

        return CodexAdapter(codex_home=tmp_path / "codex-home")
    from openphysics.providers.opencode.adapter import OpenCodeAdapter

    return OpenCodeAdapter()


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_write_of_agents_md_that_fails_partway_leaves_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    agents = project / "AGENTS.md"
    original = b"# My rules for this project\n\nkeep every one of these lines\n" * 3
    agents.write_bytes(original)
    adapter = _writer_adapter(tmp_path, harness)

    full_after(monkeypatch, 12)
    target = adapter._write_root_guidance(project, body="THE BODY\n", previous_body=None)
    monkeypatch.undo()

    assert agents.read_bytes() == original
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == (
        f"{agents} could not be written ({os.strerror(28)}), so the managed guidance "
        "block is not installed."
    )


def test_a_file_that_changed_meanwhile_is_read_and_merged_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.providers import _harness_files
    from openphysics.providers.root_guidance import write_managed_guidance

    agents = tmp_path / "AGENTS.md"
    agents.write_bytes(b"# Mine\n")
    real = _harness_files.replace_bytes
    calls: list[bytes] = []

    def meanwhile(path, data, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(data)
        if len(calls) <= edits:
            agents.write_bytes(b"# Mine, edited\n" * len(calls))
        return real(path, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    edits = 1
    merged = write_managed_guidance(agents, "BODY")
    assert isinstance(merged, str) and merged.startswith("# Mine, edited\n")
    assert agents.read_bytes() == merged.encode("utf-8")
    assert len(calls) == 2

    # A file that changes again is left as the person left it, and the answer
    # says why.
    calls.clear()
    edits = 2
    answer = write_managed_guidance(agents, "OTHER BODY")
    assert isinstance(answer, _harness_files.Cannot)
    assert answer.reason == "the file changed after OpenPhysics read it"
    assert agents.read_bytes() == b"# Mine, edited\n# Mine, edited\n"


@pytest.mark.parametrize("style", sorted(_PROSE))
def test_claude_codes_import_is_appended_in_the_files_line_ending(
    tmp_path: Path, style: str
) -> None:
    prose, ending = _PROSE[style]
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_bytes(prose.encode("utf-8"))
    assert ensure_claude_md_import(tmp_path) == (claude_md, True)
    block = (
        f"{_OPENPHYSICS_IMPORT_BLOCK_HEADER}\n{OPENPHYSICS_CLAUDE_MD_IMPORT}\n"
        f"{_OPENPHYSICS_IMPORT_BLOCK_FOOTER}\n"
    ).replace("\n", ending)
    assert claude_md.read_bytes() == (prose + ending * _lacking(prose) + block).encode("utf-8")


def test_claude_codes_import_keeps_four_trailing_newlines_and_trailing_space(
    tmp_path: Path,
) -> None:
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_bytes(b"# Mine  \n\n\n\n")
    ensure_claude_md_import(tmp_path)
    assert claude_md.read_bytes() == (
        "# Mine  \n\n\n\n"
        f"{_OPENPHYSICS_IMPORT_BLOCK_HEADER}\n{OPENPHYSICS_CLAUDE_MD_IMPORT}\n"
        f"{_OPENPHYSICS_IMPORT_BLOCK_FOOTER}\n"
    ).encode("utf-8")


def test_claude_codes_import_write_that_fails_partway_leaves_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_md = tmp_path / "CLAUDE.md"
    original = b"# My rules for this project\n\nkeep every one of these lines\n" * 3
    claude_md.write_bytes(original)
    full_after(monkeypatch, 12)
    with pytest.raises(OSError) as raised:
        ensure_claude_md_import(tmp_path)
    monkeypatch.undo()
    assert raised.value.errno == 28
    assert claude_md.read_bytes() == original


@pytest.mark.parametrize("style", sorted(_PROSE))
def test_the_retire_pass_cuts_a_block_and_keeps_every_other_byte(
    tmp_path: Path, style: str
) -> None:
    prose, ending = _PROSE[style]
    (tmp_path / ".openphysics").mkdir()
    agents = tmp_path / "AGENTS.md"
    tail = (ending + "tail" + ending).encode("utf-8")
    agents.write_bytes(
        prose.encode("utf-8") + _block_in("codex\nguidance", ending) + ending.encode() + tail
    )
    _retire.retire_previous_harness(tmp_path, incoming=_retire.CLAUDE_CODE)
    assert agents.read_bytes() == prose.encode("utf-8") + tail


def test_the_retire_pass_write_that_fails_partway_leaves_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".openphysics").mkdir()
    agents = tmp_path / "AGENTS.md"
    original = ("# Mine\n\n" + _block("codex\nguidance") + "\n\ntail\n").encode("utf-8")
    agents.write_bytes(original)
    full_after(monkeypatch, 12)
    result = _retire.retire_previous_harness(tmp_path, incoming=_retire.CLAUDE_CODE)
    monkeypatch.undo()
    assert agents.read_bytes() == original
    assert result.metadata["failed"] == [f"AGENTS.md ({os.strerror(28)})"]


def test_claude_codes_import_over_a_file_that_changed_meanwhile_is_made_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.providers import _harness_files

    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_bytes(b"# Mine\n")
    real = _harness_files.replace_bytes
    calls: list[int] = []

    def meanwhile(path, data, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) <= edits:
            claude_md.write_bytes(claude_md.read_bytes() + b"a person's line\n")
        return real(path, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    edits = 1
    assert ensure_claude_md_import(tmp_path) == (claude_md, True)
    assert len(calls) == 2
    text = claude_md.read_text(encoding="utf-8")
    assert text.startswith("# Mine\na person's line\n\n") and OPENPHYSICS_CLAUDE_MD_IMPORT in text

    claude_md.write_bytes(b"# Mine\n")
    calls.clear()
    edits = 2
    with pytest.raises(OSError) as raised:
        ensure_claude_md_import(tmp_path)
    assert raised.value.strerror == "the file changed after OpenPhysics read it"
    assert claude_md.read_bytes() == b"# Mine\na person's line\na person's line\n"


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_hard_linked_root_file_stays_one_file_through_a_compose(
    tmp_path: Path, harness: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    agents = project / "AGENTS.md"
    agents.write_text("# Mine\n", encoding="utf-8")
    other = tmp_path / "AGENTS.shared.md"
    os.link(agents, other)

    _compose(project, harness)

    assert os.path.samefile(agents, other) and agents.stat().st_nlink == 2
    text = other.read_text(encoding="utf-8")
    assert text.startswith("# Mine\n") and HEADER in text


@pytest.mark.parametrize("harness", _HARNESSES)
def test_a_linked_root_file_is_replaced_where_the_link_leads(
    tmp_path: Path, harness: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "AGENTS.md").write_text("# Mine\n", encoding="utf-8")
    (project / "AGENTS.md").symlink_to(Path("..") / "dotfiles" / "AGENTS.md")

    _compose(project, harness)

    assert (project / "AGENTS.md").is_symlink()
    text = (dotfiles / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith("# Mine\n") and HEADER in text
    assert [p.name for p in dotfiles.iterdir()] == ["AGENTS.md"]
