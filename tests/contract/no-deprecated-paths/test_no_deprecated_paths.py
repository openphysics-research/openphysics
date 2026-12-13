"""No deprecated brief-render paths.

Briefs are DB rows delivered by ``brief_id``; the legacy file-rendered
brief pipeline (``render_brief.py``, ``templates/brief.md``) must neither
exist on disk nor be referenced from source.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPRECATED_BASENAMES = ("render_brief.py",)
DEPRECATED_PATH_FRAGMENTS = ("render_brief.py", "templates/brief.md")
SCAN_ROOTS = ("src", "openphysics-extension/src")


def test_deprecated_files_do_not_exist() -> None:
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for basename in DEPRECATED_BASENAMES
        for path in REPO_ROOT.rglob(basename)
        if ".venv" not in path.parts and "node_modules" not in path.parts
    ]
    offenders += [
        "templates/brief.md"
        for candidate in [
            REPO_ROOT / "src" / "openphysics" / "templates" / "brief.md"
        ]
        if candidate.exists()
    ]
    assert not offenders, f"Deprecated brief-render paths present: {offenders}"


def test_source_does_not_reference_deprecated_paths() -> None:
    offenders: list[str] = []
    for root in SCAN_ROOTS:
        base = REPO_ROOT / root
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".md", ".ts", ".json", ".yaml"}:
                continue
            if "node_modules" in path.parts or "dist" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for fragment in DEPRECATED_PATH_FRAGMENTS:
                if fragment in text:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}: {fragment}")
    assert not offenders, f"Deprecated brief-render references: {offenders}"
