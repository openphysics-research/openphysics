from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities.literature import (
    Identifiers,
    LiteratureCatalog,
    LiteratureCapability,
    LiteratureConfig,
    Paper,
    parse_identifier,
    sanitize_folder,
)
from openphysics.errors import ValidationError
from openphysics import formatting
from openphysics.mcp.lit_tools import lit_check_literature_consistency
from openphysics.store import ensure_project


def _paper(
    *,
    inspire_texkey: str | None = None,
    arxiv_id: str | None = None,
    doi: str | None = None,
    title: str = "A useful paper",
    authors: list[str] | None = None,
    abstract: str = "Abstract",
    publication_year: int | None = 2024,
    bibtex: str = "",
    relevance: str | None = None,
    tier: int = 1,
    tags: list[str] | None = None,
) -> Paper:
    return Paper(
        identifiers=Identifiers(inspire_texkey=inspire_texkey, arxiv_id=arxiv_id, doi=doi),
        folder="",
        title=title,
        authors=authors or ["Alice Example", "Bob Example"],
        abstract=abstract,
        publication_year=publication_year,
        bibtex=bibtex,
        relevance=relevance,
        tier=tier,
        tags=tags or [],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", ["paper", "literature"])
async def test_consistency_reports_directory_listing_failures(
    project_root: Path, chmod, locked: str,
) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    paper = await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", tier=2))
    folder = catalog.literature_dir / paper.folder
    folder.mkdir(exist_ok=True)
    (folder / "main.tex").touch()
    orphan = catalog.literature_dir / "orphan"
    orphan.mkdir()
    inaccessible = folder if locked == "paper" else catalog.literature_dir
    chmod(inaccessible, 0o311)

    report = await catalog.check_consistency()

    assert not report["ok"]
    assert report["missing_files"] == []
    assert report["orphan_folders"] == (["orphan"] if locked == "paper" else [])
    assert report["inaccessible_paths"] == [
        f"'{inaccessible.relative_to(project_root).as_posix()}' could not be accessed "
        "(Permission denied)."
    ]


@pytest.mark.asyncio
async def test_consistency_distinguishes_unsearchable_and_missing_files(
    project_root: Path, chmod,
) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    inaccessible = await catalog.upsert_metadata(
        _paper(arxiv_id="2409.02982", bibtex="@article{held}")
    )
    absent = await catalog.upsert_metadata(
        _paper(arxiv_id="2410.02982", bibtex="@article{gone}")
    )
    (catalog.literature_dir / absent.folder / "cite.bib").unlink()
    chmod(catalog.literature_dir / inaccessible.folder, 0)

    report = await catalog.check_consistency()

    assert [entry["folder"] for entry in report["missing_files"]] == [absent.folder]
    assert report["inaccessible_paths"] == [
        f"'literature/{inaccessible.folder}/cite.bib' could not be accessed (Permission denied)."
    ]
    backend = SimpleNamespace(
        formatting=formatting,
        capabilities={"literature": LiteratureCapability(
            store.paths, store, config=LiteratureConfig(enabled=True),
        )},
    )
    rendered = await lit_check_literature_consistency(backend)
    assert f"{absent.folder}: cite.bib missing" in rendered
    assert report["inaccessible_paths"][0] in rendered


@pytest.mark.asyncio
async def test_consistency_checks_that_a_catalogue_bibliography_can_be_read(
    project_root: Path, chmod,
) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    paper = await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", bibtex="@article{held}"))
    bib = catalog.literature_dir / paper.folder / "cite.bib"
    chmod(bib, 0)

    report = await catalog.check_consistency()

    assert not report["ok"] and not report["missing_files"]
    assert report["inaccessible_paths"] == [
        f"'literature/{paper.folder}/cite.bib' could not be accessed (Permission denied)."
    ]


def test_identifier_parsing_key_priority_and_folder_sanitization() -> None:
    assert parse_identifier("Firat:2024ajp").inspire_texkey == "Firat:2024ajp"
    assert parse_identifier("2409.02982").arxiv_id == "2409.02982"
    assert parse_identifier("hep-th/0102085").arxiv_id == "hep-th/0102085"
    assert parse_identifier("doi:10.1000/foo").doi == "10.1000/foo"


def test_arxiv_identifiers_canonicalize_to_bare_unversioned_form() -> None:
    """`arXiv:` prefixes and `vN` suffixes strip at the parse boundary — the
    catalog stores the bare unversioned id, and exact-equality lookups must
    see one spelling per paper. A prefixed id previously classified as an
    INSPIRE texkey (missing lookups and breaking arXiv-fallback resolution)."""
    assert parse_identifier("arXiv:2409.02982").arxiv_id == "2409.02982"
    assert parse_identifier("arxiv:2409.02982").arxiv_id == "2409.02982"
    assert parse_identifier("arXiv: 2409.02982").arxiv_id == "2409.02982"
    assert parse_identifier("2409.02982v2").arxiv_id == "2409.02982"
    assert parse_identifier("arXiv:2409.02982v3").arxiv_id == "2409.02982"
    assert parse_identifier("arXiv:hep-th/0102085").arxiv_id == "hep-th/0102085"
    assert parse_identifier("hep-th/0102085v1").arxiv_id == "hep-th/0102085"
    # texkeys keep flowing to the texkey branch untouched
    assert parse_identifier("Arefeva:1974jv").inspire_texkey == "Arefeva:1974jv"

    ids = Identifiers(inspire_texkey="Firat:2024ajp", arxiv_id="2409.02982", doi="10.1000/foo")
    assert ids.paper_key == "Firat:2024ajp"
    assert ids.folder_base() == "Firat_2024ajp"
    assert sanitize_folder("CON") == "CON_"
    assert sanitize_folder("a/b:c?. ") == "a_b_c"
    assert sanitize_folder("<<<") == "paper"


@pytest.mark.asyncio
async def test_literature_catalog_crud_filters_projection_and_audit(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    inserted = await catalog.upsert_metadata(
        _paper(
            arxiv_id="2409.02982",
            title="Quantum widgets",
            authors=["Alice Example", "Bob Example"],
            bibtex="@article{widgets}\n",
            relevance="seed paper",
            tags=["hep-th"],
        )
    )

    assert inserted.paper_key == "2409.02982"
    assert inserted.folder == "2409.02982"
    assert inserted.build_policy == "buildable"
    assert (project_root / "literature" / "2409.02982" / "cite.bib").read_text(encoding="utf-8") == "@article{widgets}\n"

    found = await catalog.find("2409.02982")
    assert found is not None
    assert found.title == "Quantum widgets"
    assert [paper.paper_key for paper in await catalog.list(tag="hep-th")] == ["2409.02982"]
    assert [paper.paper_key for paper in await catalog.list(author="alice example")] == ["2409.02982"]
    assert [paper.paper_key for paper in await catalog.list(year=2024)] == ["2409.02982"]
    assert [paper.paper_key for paper in await catalog.list(tier=1)] == ["2409.02982"]

    updated = await catalog.update_paper(
        "2409.02982",
        relevance="used in intro",
        add_tags=["strings"],
        remove_tags=["hep-th"],
        set_tier=2,
        set_build_policy="do_not_build",
        main_tex="source/main.tex",
        actor="human",
    )

    assert updated.relevance == "used in intro"
    assert updated.tags == ["strings"]
    assert updated.tier == 2
    assert updated.build_policy == "do_not_build"
    assert updated.main_tex == "source/main.tex"

    with pytest.raises(ValidationError):
        await catalog.update_paper("2409.02982", set_build_policy="maybe")

    changes = store.get_change_log(limit=None)
    paper_changes = [change for change in changes if change.target_kind == "paper"]
    assert any(change.operation == "paper_register" for change in paper_changes)
    assert any(change.operation == "paper_update" and change.field == "relevance" for change in paper_changes)
    assert any(change.operation == "paper_update" and change.field == "build_policy" for change in paper_changes)
    assert all(change.node_id is None and change.node_label_snapshot is None for change in paper_changes)
    assert {change.target_label_snapshot for change in paper_changes} == {"2409.02982"}


@pytest.mark.asyncio
async def test_literature_catalog_upgrades_arxiv_only_row_and_moves_projection(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    await catalog.upsert_metadata(
        _paper(arxiv_id="2409.02982", title="Early metadata", bibtex="@article{arxiv}\n")
    )
    old_folder = project_root / "literature" / "2409.02982"
    assert old_folder.is_dir()

    upgraded = await catalog.upsert_metadata(
        _paper(
            inspire_texkey="Firat:2024ajp",
            arxiv_id="2409.02982",
            title="INSPIRE metadata",
            bibtex="@article{inspire}\n",
        )
    )

    assert upgraded.paper_key == "Firat:2024ajp"
    assert upgraded.folder == "Firat_2024ajp"
    assert upgraded.old_folders == ["2409.02982"]
    assert not old_folder.exists()
    assert (project_root / "literature" / "Firat_2024ajp" / "cite.bib").read_text(encoding="utf-8") == "@article{inspire}\n"
    assert len(await catalog.list()) == 1


@pytest.mark.asyncio
async def test_literature_catalog_folder_collision_uses_deterministic_suffix(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    first = await catalog.upsert_metadata(_paper(doi="10.1000/a:b", title="First"))
    second = await catalog.upsert_metadata(_paper(doi="10.1000/a/b", title="Second"))

    assert first.folder == "10.1000_a_b"
    assert second.folder.startswith("10.1000_a_b__")
    assert second.folder != first.folder


@pytest.mark.asyncio
async def test_literature_consistency_reports_projection_drift(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    paper = await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", bibtex="@article{widgets}\n", tier=2))
    (project_root / "literature" / paper.folder / "cite.bib").unlink()
    (project_root / "literature" / "orphan").mkdir()

    report = await catalog.check_consistency()

    assert report["ok"] is False
    assert any(item["issue"] == "cite.bib missing" for item in report["missing_files"])
    assert any(item["issue"] == "directory is empty" for item in report["missing_files"])
    assert report["orphan_folders"] == ["orphan"]


def test_failed_paper_audit_rolls_back_paper_write(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ensure_project(project_root)

    def boom(*args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        raise RuntimeError("audit failed")

    monkeypatch.setattr(store, "_log_paper_change", boom)
    with pytest.raises(RuntimeError, match="audit failed"):
        store.upsert_paper_metadata(
            _paper(arxiv_id="2409.02982", title="Rollback target").to_store_dict()
        )

    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == 0


def test_duplicate_merge_preserves_the_duplicates_old_folder_history(
    project_root: Path,
) -> None:
    """`paper_old_folders.old_folder` is globally UNIQUE, so re-inserting the
    duplicate's history under the survivor was silently dropped by INSERT OR
    IGNORE and then cascade-deleted with the duplicate row. The merge must
    re-parent those rows instead: data-model.md §Literature holds that
    `paper_old_folders` preserves prior projection folders across an identifier
    merge, and `check_literature_consistency` resolves the disk link against
    `folder ∪ old_folders`."""
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        {
            "arxiv_id": "2501.00001",
            "title": "Primary paper",
            "folder_base": "A_new",
            "old_folders": ["A_old"],
        }
    )
    store.upsert_paper_metadata(
        {
            "doi": "10.1000/dup",
            "title": "Duplicate paper",
            "folder_base": "B_new",
            "old_folders": ["B_old", "B_older"],
        }
    )

    # A record carrying both identifiers merges the two rows.
    store.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "doi": "10.1000/dup", "title": "Primary paper"}
    )

    survivor = store.find_paper({"arxiv_id": "2501.00001"})
    assert survivor is not None
    assert survivor["folder"] == "A_new"
    # The duplicate's own history AND its current folder (a projection the
    # survivor is now answerable for) are all carried across.
    assert survivor["old_folders"] == ["A_old", "B_new", "B_old", "B_older"]

    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        # The global UNIQUE still holds — nothing was duplicated to save it.
        total, distinct = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT old_folder) FROM paper_old_folders"
        ).fetchone()
        assert total == distinct == 4
        # No row was left orphaned under the deleted duplicate.
        assert conn.execute(
            "SELECT COUNT(*) FROM paper_old_folders WHERE paper_id != ?",
            (survivor["paper_id"],),
        ).fetchone()[0] == 0

    paper_changes = [
        change for change in store.get_change_log(limit=None)
        if change.target_kind == "paper"
    ]
    assert any(change.field == "merge" for change in paper_changes)
    folder_audit = [change for change in paper_changes if change.field == "old_folders"]
    assert len(folder_audit) == 1
    assert "B_old" in folder_audit[0].new_value
    assert "B_old" not in (folder_audit[0].old_value or "")


@pytest.mark.asyncio
async def test_literature_catalog_rejects_empty_update(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", title="Validation target"))

    with pytest.raises(ValidationError, match="At least one"):
        await catalog.update_paper("2409.02982")


@pytest.mark.asyncio
async def test_inspire_resolved_paper_findable_by_every_identifier(
    project_root: Path,
) -> None:
    """A paper carrying inspire_texkey + arxiv_id + doi (the shape INSPIRE
    resolution produces) populates all three columns and is findable by each.
    The store dict exposes the ids as separate columns, not an aggregate
    ``identifiers`` key — only ``Paper.to_dict()`` aggregates them."""
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    await catalog.upsert_metadata(
        _paper(
            inspire_texkey="Callebaut:2025uye",
            arxiv_id="2512.21255",
            doi="10.1000/xyz",
            title="Resolved paper",
        )
    )

    for needle in ("Callebaut:2025uye", "2512.21255", "doi:10.1000/xyz"):
        found = await catalog.find(needle)
        assert found is not None, f"find({needle!r}) returned None"
        assert found.identifiers.inspire_texkey == "Callebaut:2025uye"
        assert found.identifiers.arxiv_id == "2512.21255"
        assert found.identifiers.doi == "10.1000/xyz"

    row = store.list_papers()[0]
    assert (row["inspire_texkey"], row["arxiv_id"], row["doi"]) == (
        "Callebaut:2025uye",
        "2512.21255",
        "10.1000/xyz",
    )
    # The store dict carries the ids as separate columns; the aggregate key
    # lives only on the capability-facing Paper.to_dict().
    assert "identifiers" not in row


@pytest.mark.asyncio
async def test_prefixed_and_versioned_arxiv_lookups_hit_the_bare_row(
    project_root: Path,
) -> None:
    """A paper registered under the bare id is findable by every arXiv
    spelling an agent plausibly pastes — prefixed, versioned, or both."""
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    await catalog.upsert_metadata(
        _paper(inspire_texkey="Kim:2023qbl", arxiv_id="2307.12368", title="Bare row")
    )

    for needle in ("arXiv:2307.12368", "2307.12368v2", "arXiv:2307.12368v2"):
        found = await catalog.find(needle)
        assert found is not None, f"find({needle!r}) returned None"
        assert found.identifiers.arxiv_id == "2307.12368"


@pytest.mark.asyncio
async def test_regenerate_references_bib_consolidates_and_dedups(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    await catalog.upsert_metadata(
        _paper(arxiv_id="2409.02982", bibtex="@article{Widgets:2024, title={W}}\n")
    )
    await catalog.upsert_metadata(
        _paper(arxiv_id="2401.00001", bibtex="@article{Gadgets:2024, title={G}}\n")
    )
    # A distinct paper whose BibTeX reuses an existing cite key must not duplicate it.
    await catalog.upsert_metadata(
        _paper(arxiv_id="1912.00002", bibtex="@article{Widgets:2024, title={dup}}\n")
    )

    references = project_root / "literature" / "references.bib"
    text = references.read_text(encoding="utf-8")
    assert "@article{Gadgets:2024" in text
    assert text.count("@article{Widgets:2024") == 1


@pytest.mark.asyncio
async def test_registration_tags_union_rather_than_replace(project_root: Path) -> None:
    """The upsert merges incoming tags into the row's own set. That is what
    makes `register_papers`' entry-level `tags` additive — re-registering a
    paper with a second tag keeps the first, and a curated tag survives a
    registration that names none."""
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)

    await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", tags=["hep-th"]))
    await catalog.upsert_metadata(_paper(arxiv_id="2409.02982", tags=["review"]))

    merged = await catalog.find("2409.02982")
    assert merged is not None
    assert merged.tags == ["hep-th", "review"]

    await catalog.upsert_metadata(_paper(arxiv_id="2409.02982"))
    kept = await catalog.find("2409.02982")
    assert kept is not None
    assert kept.tags == ["hep-th", "review"]
