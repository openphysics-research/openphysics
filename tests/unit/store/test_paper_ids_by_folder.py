"""The catalogue's folders, each with the paper it projects."""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


def test_each_folder_names_its_own_paper(project_root: Path) -> None:
    store = ensure_project(project_root)
    first = store.upsert_paper_metadata({"inspire_texkey": "First:2000aa", "title": "One"})
    second = store.upsert_paper_metadata({"arxiv_id": "2001.00002", "title": "Two"})

    assert store.paper_ids_by_folder() == {
        first["folder"]: first["paper_id"],
        second["folder"]: second["paper_id"],
    }


def test_an_empty_catalogue_has_no_folder(project_root: Path) -> None:
    store = ensure_project(project_root)

    assert store.paper_ids_by_folder() == {}
