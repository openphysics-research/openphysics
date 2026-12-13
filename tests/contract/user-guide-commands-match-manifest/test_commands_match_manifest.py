"""The commands the guide lists are the commands the extension registers.

`docs/reference/commands.md` is hand-written, so a command added, renamed, or
removed in the extension manifest would leave the page behind and send a reader
to the Command Palette for a title that is not there. The page carries most
titles as bold palette names in its tables and the authoring ones as a run of
names after a shared **OpenPhysics:** prefix; both forms are read here and
compared with the `contributes.commands` titles in
`openphysics-extension/package.json`.

A title the page omits on purpose is listed in `EXEMPT` and must still exist in
the manifest, so an exemption cannot outlive its command.

Both sides live in the published tree, so a public clone runs this.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "openphysics-extension" / "package.json"
PAGE = REPO_ROOT / "docs" / "reference" / "commands.md"

#: Every palette title shares this prefix, which the authoring paragraph names
#: once for the run of commands that follow it.
PREFIX = "OpenPhysics: "

#: Titles the manifest registers and the page leaves out by decision. Each one
#: is asserted to exist in the manifest.
EXEMPT: frozenset[str] = frozenset()

#: A palette title as the tables render it: bold, prefix included. The class
#: excludes `*`, so the match stops at the closing emphasis. `**OpenPhysics:**`
#: in the authoring paragraph carries no space after the colon and is not a
#: title, so it does not match.
BOLD_TITLE = re.compile(r"\*\*(" + re.escape(PREFIX) + r"[^*]+)\*\*")

AUTHORING_HEADING = "## Authoring and developer commands"
AUTHORING_LEAD_IN = "followed by:"

#: The end of the sentence that lists the authoring names: a period followed by
#: whitespace or the end of the section. `Backup….` ends that way; the periods
#: inside `(.tmp/config.json)` are followed by a letter and do not.
SENTENCE_END = re.compile(r"\.(?:\s|$)")


def _manifest_titles() -> set[str]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {command["title"] for command in manifest["contributes"]["commands"]}


def _authoring_section(page: str) -> str:
    """The authoring section as one line, its wrapping undone."""
    start = page.find(AUTHORING_HEADING)
    assert start != -1, f"{PAGE.name} has no '{AUTHORING_HEADING}' section"
    body = page[start + len(AUTHORING_HEADING) :]
    end = body.find("\n## ")
    if end != -1:
        body = body[:end]
    return " ".join(body.split())


def _authoring_titles(page: str) -> list[str]:
    """The authoring titles, reconstructed from the paragraph's run of names.

    The names follow `followed by:` as a comma-separated run ending with
    `and <last name>.`; the sentence's own period is dropped and the ellipsis
    that belongs to a title is kept.
    """
    section = _authoring_section(page)
    lead_in = section.find(AUTHORING_LEAD_IN)
    assert lead_in != -1, (
        f"the authoring section of {PAGE.name} no longer names its commands "
        f"after '{AUTHORING_LEAD_IN}'"
    )
    tail = section[lead_in + len(AUTHORING_LEAD_IN) :]
    sentence_end = SENTENCE_END.search(tail)
    assert sentence_end is not None, (
        f"the authoring sentence in {PAGE.name} does not end in a period"
    )
    run = tail[: sentence_end.start()]

    titles = []
    for name in run.split(","):
        name = name.strip()
        if name.startswith("and "):
            name = name[len("and ") :]
        assert name, f"the authoring run in {PAGE.name} has an empty name"
        titles.append(PREFIX + name)
    return titles


def _page_titles() -> set[str]:
    page = PAGE.read_text(encoding="utf-8")
    return set(BOLD_TITLE.findall(page)) | set(_authoring_titles(page))


def test_every_exemption_still_exists_in_the_manifest() -> None:
    stale = sorted(EXEMPT - _manifest_titles())
    assert not stale, f"exemptions for commands the manifest no longer has: {stale}"


def test_the_page_lists_every_command_the_manifest_registers() -> None:
    manifest = _manifest_titles() - EXEMPT
    page = _page_titles()
    missing_from_page = sorted(manifest - page)
    missing_from_manifest = sorted(page - manifest)
    assert not (missing_from_page or missing_from_manifest), (
        f"commands the manifest registers and the page does not list: "
        f"{missing_from_page}; "
        f"titles the page lists and the manifest does not register: "
        f"{missing_from_manifest}"
    )
