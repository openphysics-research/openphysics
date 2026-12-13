"""OpenPhysics module launches use Python's safe path option."""

import re
from pathlib import Path


_PUBLIC = Path(__file__).resolve().parents[2]
_ARGUMENTS = re.compile(
    r"""(?P<safe>['"]-P['"]\s*,\s*)?['"]-m['"]\s*,\s*f?['"`]openphysics(?=[.'"`])"""
)
# Shell-form invocations include the interpolated Claude Code and Codex
# hook module. A bare '-m openphysics.hooks.' ownership marker is not a command.
_COMMAND = re.compile(
    r"""(?<=\s)(?P<safe>-P[ \t]+)?-m[ \t]+(?:openphysics(?=[.\s'"`]|$)|\{module\}(?= --harness))"""
)


def test_openphysics_module_launches_use_safe_path() -> None:
    paths = [
        *(_PUBLIC / "src" / "openphysics").rglob("*"),
        *(_PUBLIC / "openphysics-extension" / "src").rglob("*"),
        _PUBLIC / "openphysics-extension" / "package.json",
        *(_PUBLIC / "tools").rglob("*"),
    ]
    unsafe = []
    for path in sorted(paths):
        relative = path.relative_to(_PUBLIC)
        if path.suffix not in {".py", ".ts", ".js", ".cjs", ".mjs", ".json", ".sh", ".ps1"}:
            continue
        if {"test", "skill-source", "node_modules"} & set(relative.parts):
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # Other tests can remove their temporary translator modules during the scan.
            continue
        for pattern in (_ARGUMENTS, _COMMAND):
            for match in pattern.finditer(source):
                if match["safe"] is None:
                    line = source.count("\n", 0, match.start()) + 1
                    unsafe.append(f"{relative}:{line}")
    assert not unsafe, "OpenPhysics module launches missing -P:\n" + "\n".join(unsafe)
