"""Onboarded-material manifests carry per-item ``build_policy`` and ``import_id``."""
from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.store import ensure_project


def test_onboarded_files_manifest_round_trip(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.set_onboarded_files(
        [
            {
                "import_id": "imp-0123456789abcdef",
                "path": "openphysics-imports/notes.md",
                "build_policy": "buildable",
            },
            {
                "import_id": "imp-fedcba9876543210",
                "path": "openphysics-imports/chapter/",
                "build_policy": "do_not_build",
            },
        ]
    )
    assert store.get_onboarded_files() == [
        {
            "import_id": "imp-0123456789abcdef",
            "path": "openphysics-imports/notes.md",
            "build_policy": "buildable",
        },
        {
            "import_id": "imp-fedcba9876543210",
            "path": "openphysics-imports/chapter/",
            "build_policy": "do_not_build",
        },
    ]


def test_onboarded_files_backfill_mints_once_and_persists(project_root: Path) -> None:
    """A manifest written before ``import_id`` gets one on the first read, kept after."""
    store = ensure_project(project_root)
    store.set_onboarded_files(
        [{"path": "openphysics-imports/notes.md", "build_policy": "buildable"}]
    )

    first = store.get_onboarded_files()
    assert first[0]["import_id"].startswith("imp-")
    assert len(first[0]["import_id"]) == len("imp-") + 16

    assert store.get_onboarded_files() == first

    # Persisted, not recomputed: a fresh store object over the same project
    # reads the id the first read minted.
    assert ensure_project(project_root).get_onboarded_files() == first


def test_onboarded_transcripts_backfill_mints_once_and_persists(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.set_onboarded_transcripts(
        [
            {
                "share_url": "https://example.test/share/a",
                "source": "claude",
                "status": "imported",
                "dir": "openphysics-imports/transcripts/a",
            },
            {
                "share_url": "https://example.test/share/b",
                "source": "claude",
                "status": "failed",
                "error": "boom",
            },
        ]
    )

    first = store.get_onboarded_transcripts()
    minted = [row["import_id"] for row in first]
    assert all(value.startswith("imp-") for value in minted)
    assert len(set(minted)) == 2

    assert store.get_onboarded_transcripts() == first
    assert ensure_project(project_root).get_onboarded_transcripts() == first


def test_normalize_onboard_items_accepts_strings_and_mappings() -> None:
    normalize = BackendService._normalize_onboard_items
    assert normalize(
        [
            "/a/notes.md",
            {"path": "/b.md", "build_policy": "buildable"},
            {"path": "/c.md", "build_policy": "bogus"},
            {"path": "   "},
        ],
        "path",
    ) == [
        ("/a/notes.md", "do_not_build"),
        ("/b.md", "buildable"),
        ("/c.md", "do_not_build"),
    ]
