#!/usr/bin/env python3
"""Gate: every npm install-script package must be on the reviewed allowlist.

npm lifecycle scripts (preinstall/install/postinstall) execute arbitrary code
on the machine running `npm install`/`npm ci` — the vector used by registry
supply-chain worms. This gate pins the reviewed set: each committed
package-lock.json is compared against tools/release/install-script-allowlist.json,
and both an unlisted `hasInstallScript` package and a stale allowlist entry
fail, so the list always states exactly what is present.

Every committed lockfile must appear in the allowlist map; a new npm root
cannot dodge the gate. Static and offline; exit 0/1.

The scan is rooted at the tree this script lives in and the lockfile paths are
relative to that root. `--root` and `--allowlist` retarget both, so a tree that
carries its own npm roots can reuse the same comparison against its own list.

Note: the tools/release/packaging root is installed with --ignore-scripts, so
its listed entries are reviewed-presence only and never execute.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = REPO_ROOT / "tools" / "release" / "install-script-allowlist.json"


def committed_lockfiles(root: Path) -> list[str]:
    output = subprocess.run(
        ["git", "ls-files", "*package-lock.json", "**/package-lock.json"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted({line.strip() for line in output.splitlines() if line.strip()})


def install_script_entries(lockfile: Path) -> set[str]:
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    entries: set[str] = set()
    for path, meta in lock.get("packages", {}).items():
        if not path or not meta.get("hasInstallScript"):
            continue
        name = path.split("node_modules/")[-1]
        entries.add(f"{name}@{meta.get('version', '?')}")
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="tree to scan for committed lockfiles (default: this script's tree)",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=ALLOWLIST_PATH,
        help="reviewed allowlist JSON (default: tools/release/install-script-allowlist.json)",
    )
    parser.add_argument(
        "--skip-prefix",
        action="append",
        default=[],
        metavar="PREFIX",
        help="omit lockfiles under this path prefix; repeatable",
    )
    args = parser.parse_args()
    root: Path = args.root.resolve()
    allowlist_path: Path = args.allowlist.resolve()

    allowlist: dict[str, list[str]] = json.loads(
        allowlist_path.read_text(encoding="utf-8")
    )
    lockfiles = [
        relative
        for relative in committed_lockfiles(root)
        if not any(relative.startswith(prefix) for prefix in args.skip_prefix)
    ]
    problems: list[str] = []

    for relative in lockfiles:
        if relative not in allowlist:
            problems.append(
                f"{relative}: committed lockfile has no entry in "
                f"{allowlist_path.name}; add one (may be an empty list)."
            )

    for relative in sorted(allowlist):
        if relative not in lockfiles:
            problems.append(
                f"{relative}: allowlisted lockfile is not committed; remove the entry."
            )
            continue
        actual = install_script_entries(root / relative)
        approved = set(allowlist[relative])
        for entry in sorted(actual - approved):
            problems.append(
                f"{relative}: {entry} has npm lifecycle scripts and is not on the "
                "reviewed allowlist. Review the package's scripts, then add "
                f"'{entry}' to {allowlist_path.name}."
            )
        for entry in sorted(approved - actual):
            problems.append(
                f"{relative}: allowlist entry '{entry}' is no longer present in the "
                "lockfile; remove it so the list stays exact."
            )

    if problems:
        print("install-script gate FAILED:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    total = sum(len(entries) for entries in map(install_script_entries,
                (root / rel for rel in lockfiles)))
    print(
        f"install-script gate ok: {len(lockfiles)} lockfile(s), "
        f"{total} reviewed install-script package(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
