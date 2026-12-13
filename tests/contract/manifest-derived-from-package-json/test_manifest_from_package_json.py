"""The extension install manifest derives from package.json ``files``.

No hand-maintained manifest constant exists anywhere; the ``files`` allowlist
carries the shipped set and excludes tests.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
EXTENSION_ROOT = REPO_ROOT / "openphysics-extension"


def _package_json() -> dict:
    return json.loads((EXTENSION_ROOT / "package.json").read_text(encoding="utf-8"))


def test_files_field_is_the_manifest() -> None:
    files = _package_json().get("files")
    assert isinstance(files, list) and files, (
        "openphysics-extension/package.json must carry a non-empty `files` "
        "allowlist — it is the install manifest (S21)."
    )
    assert "dist" in files, "the bundled extension entry point ships from dist/"


def test_files_field_excludes_tests() -> None:
    files = _package_json().get("files") or []
    offenders = [entry for entry in files if "test" in entry.lower()]
    assert not offenders, f"`files` must exclude tests (S41); offending entries: {offenders}"


def test_no_hand_maintained_manifest_constant() -> None:
    offenders: list[str] = []
    for base in (REPO_ROOT / "src", EXTENSION_ROOT / "src", REPO_ROOT / "tools"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".ts", ".js", ".sh"}:
                continue
            if "node_modules" in path.parts or "dist" in path.parts:
                continue
            if "MANIFEST_TRACKED" in path.read_text(encoding="utf-8", errors="ignore"):
                offenders.append(str(path.relative_to(REPO_ROOT)))
    assert not offenders, (
        f"hand-maintained manifest constant found (S21): {offenders}"
    )
