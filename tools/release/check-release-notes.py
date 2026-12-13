#!/usr/bin/env python3
"""Release gate: the user-facing release notes lead with the release's entry.

`CHANGELOG.md` at the public root is copy the researcher reads — it ships
inside the extension, opens in the editor after an update, and is the
Marketplace changelog tab. This gate refuses a build whose notes do not yet
describe the version being built:

- the first `## ` heading names the release version (newest first);
- that entry has content;
- no heading is `Unreleased` — a bucket that belongs to the engineering log,
  not to shipped copy.

Usage: check-release-notes.py [--changelog PATH] [--version VERSION]
Defaults: the public root's CHANGELOG.md and the pyproject version.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sys
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
HEADING = re.compile(r"^##\s+(\S+)(?:\s.*)?$")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def problems(text: str, version: str) -> list[str]:
    """Every way `text` fails to be release notes for `version`.

    HTML comments are dropped first: they do not render, so a heading or a
    paragraph inside one is neither an entry boundary nor content.
    """
    found: list[str] = []
    headings: list[tuple[int, str]] = []
    lines = COMMENT.sub("", text).splitlines()
    for index, line in enumerate(lines):
        match = HEADING.match(line)
        if match:
            headings.append((index, match.group(1)))
    if not headings:
        return [f"no '## <version>' entry; the release needs a '## {version}' entry"]
    for _, token in headings:
        if token.lower() == "unreleased":
            found.append("an 'Unreleased' heading is not shipped copy; fold it into the release entry")
    first_index, first_token = headings[0]
    if first_token != version:
        found.append(
            f"the first entry is '## {first_token}', not '## {version}'; entries are newest first"
        )
    end = headings[1][0] if len(headings) > 1 else len(lines)
    body = "\n".join(lines[first_index + 1 : end])
    if not body.strip():
        found.append(f"the '## {first_token}' entry is empty")
    return found


def project_version() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(pyproject["project"]["version"])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--changelog", type=pathlib.Path, default=ROOT / "CHANGELOG.md")
    parser.add_argument("--version", default=None)
    args = parser.parse_args(argv)
    version = args.version or project_version()
    if not args.changelog.is_file():
        print(f"release notes gate failed: {args.changelog} is missing", file=sys.stderr)
        return 1
    found = problems(args.changelog.read_text(encoding="utf-8"), version)
    if found:
        for problem in found:
            print(f"release notes gate failed: {problem}", file=sys.stderr)
        return 1
    print(f"release notes ok: {args.changelog.name} leads with {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
