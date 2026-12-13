"""The release-notes gate (`tools/release/check-release-notes.py`).

`CHANGELOG.md` at the public root is the user-facing release notes: the build
stages it into the extension and refuses to package until its first entry is
the version being built. These pin what the gate accepts and refuses.
"""
from __future__ import annotations

import importlib.util
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
GATE = REPO_ROOT / "tools" / "release" / "check-release-notes.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_release_notes", GATE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


GOOD = """# OpenPhysics release notes

What changed in each release, newest first.

<!-- maintainer note -->

## 0.2.0

- The graph viewer opens on the node you last inspected.

## 0.1.9

- First release.
"""


def test_release_notes_leading_with_the_version_pass() -> None:
    assert _load().problems(GOOD, "0.2.0") == []


def test_a_dated_heading_still_names_the_version_first() -> None:
    assert _load().problems(GOOD.replace("## 0.2.0", "## 0.2.0 (2026-09-10)"), "0.2.0") == []


def test_an_older_entry_on_top_is_refused() -> None:
    problems = _load().problems(GOOD, "0.2.1")
    assert any("'## 0.2.0', not '## 0.2.1'" in p for p in problems)


def test_an_empty_entry_is_refused() -> None:
    text = "# Notes\n\n## 0.2.0\n\n<!-- write me -->\n\n## 0.1.9\n\n- First release.\n"
    problems = _load().problems(text, "0.2.0")
    assert any("entry is empty" in p for p in problems)


def test_a_heading_inside_a_comment_is_neither_a_boundary_nor_content() -> None:
    # A commented-out draft heading does not end the entry, and the comment's
    # text is not content: the visible entry is empty.
    text = "## 0.2.0\n<!--\n## draft heading, not shipped\n- not shipped either\n-->\n\n## 0.1.9\n\n- First release.\n"
    problems = _load().problems(text, "0.2.0")
    assert any("entry is empty" in p for p in problems)
    # A commented-out older entry above the real one is not the first entry.
    text = "<!--\n## 0.1.8\n\n- retired\n-->\n\n## 0.2.0\n\n- shipped\n"
    assert _load().problems(text, "0.2.0") == []


def test_no_entries_at_all_is_refused() -> None:
    problems = _load().problems("# Notes\n\nWhat changed.\n", "0.2.0")
    assert problems and "## 0.2.0" in problems[0]


def test_an_unreleased_bucket_is_refused() -> None:
    text = "# Notes\n\n## Unreleased\n\n- soon\n\n## 0.2.0\n\n- shipped\n"
    problems = _load().problems(text, "0.2.0")
    assert any("Unreleased" in p for p in problems)
    assert any("newest first" in p for p in problems)


def test_the_build_stages_and_gates_the_notes() -> None:
    build = (REPO_ROOT / "tools" / "build.sh").read_text(encoding="utf-8")
    assert "check-release-notes.py" in build
    assert 'cp "$ROOT/CHANGELOG.md" "$EXT/CHANGELOG.md"' in build
    assert '"extension/changelog.md"' in build
    # The copy the extension opens is staged beside it and gated the same way.
    assert 'cp "$ROOT/CHANGELOG.md" "$EXT/RELEASE-NOTES.md"' in build
    assert '"extension/RELEASE-NOTES.md" in names' in build


def test_the_extension_ships_the_staged_copy_and_ignores_it_in_git() -> None:
    import json

    manifest = json.loads(
        (REPO_ROOT / "openphysics-extension" / "package.json").read_text(encoding="utf-8")
    )
    ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for staged in ("CHANGELOG.md", "RELEASE-NOTES.md"):
        assert staged in manifest["files"], "vsce's files allowlist must name it or it is left out"
        assert f"openphysics-extension/{staged}" in ignore
