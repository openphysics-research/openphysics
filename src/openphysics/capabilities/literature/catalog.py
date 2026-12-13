"""Async facade over OpenPhysics's DB-backed literature catalog."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any

from openphysics.errors import ConflictError, ValidationError
from openphysics.oscompat.regular_files import ABSENT_ERRNOS, NotRegularFileError, open_regular_file, path_kind
from openphysics.project import ProjectPaths
from openphysics.store import OpenPhysicsStore

from ..base import directory_entries, inspection_reason
from .models import IDENTIFIER_PRIORITY, Identifiers, Paper, parse_identifier


class LiteratureCatalog:
    """Paper catalog facade used by the future Literature capability."""

    def __init__(self, store: OpenPhysicsStore, paths: ProjectPaths):
        self.store = store
        self.paths = paths

    @property
    def literature_dir(self) -> Path:
        return self.paths.literature_dir

    async def list(
        self,
        *,
        tier: int | None = None,
        tag: str | None = None,
        author: str | None = None,
        year: int | None = None,
        limit: int | None = None,
    ) -> list[Paper]:
        rows = await asyncio.to_thread(
            self.store.list_papers,
            tier=tier,
            tag=tag,
            author=author,
            year=year,
            limit=limit,
        )
        return [Paper.from_store_dict(row) for row in rows]

    async def find(self, identifier: str | Identifiers) -> Paper | None:
        ids = _coerce_identifiers(identifier)
        row = await asyncio.to_thread(self.store.find_paper, ids.to_dict())
        return Paper.from_store_dict(row) if row else None

    async def upsert_metadata(
        self, paper: Paper, *, relevance_only_if_new: bool = False, actor: str = "agent"
    ) -> Paper:
        payload = paper.to_store_dict()
        if relevance_only_if_new:
            # The note applies only when the paper is new to the catalog (or
            # its stored note is empty) — a curated note is never overwritten.
            payload["relevance_if_new"] = payload.pop("relevance", None)
        row = await asyncio.to_thread(self.store.upsert_paper_metadata, payload, actor=actor)
        await asyncio.to_thread(self._apply_projection, row)
        return Paper.from_store_dict(row)

    async def update_paper(
        self,
        identifier: str | Identifiers,
        *,
        relevance: str | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        set_tier: int | None = None,
        set_build_policy: str | None = None,
        main_tex: str | None = None,
        eq_index_status: str | None = None,
        audit_operation: str = "paper_update",
        actor: str = "agent",
    ) -> Paper:
        if (
            relevance is None
            and not add_tags
            and not remove_tags
            and set_tier is None
            and set_build_policy is None
            and main_tex is None
            and eq_index_status is None
        ):
            raise ValidationError("At least one paper update field must be provided.")
        ids = _coerce_identifiers(identifier)
        row = await asyncio.to_thread(
            self.store.update_paper,
            ids.to_dict(),
            relevance=relevance,
            add_tags=add_tags,
            remove_tags=remove_tags,
            set_tier=set_tier,
            set_build_policy=set_build_policy,
            main_tex=main_tex,
            eq_index_status=eq_index_status,
            operation=audit_operation,
            actor=actor,
        )
        await asyncio.to_thread(self._apply_projection, row)
        return Paper.from_store_dict(row)

    async def check_consistency(self, *, inspire_client: Any | None = None) -> dict[str, Any]:
        papers = await self.list()
        report: dict[str, Any] = {
            "ok": True,
            "direct_duplicates": [],
            "latent_duplicates": [],
            "missing_files": [],
            "inaccessible_paths": [],
            "orphan_folders": [],
            "schema_issues": [],
            "summary": "",
        }

        for kind in IDENTIFIER_PRIORITY:
            seen: dict[str, list[Paper]] = {}
            for paper in papers:
                value = getattr(paper.identifiers, kind)
                if value:
                    seen.setdefault(value, []).append(paper)
            for value, matches in seen.items():
                if len(matches) > 1:
                    report["direct_duplicates"].append(
                        {
                            "field": kind,
                            "value": value,
                            "paper_ids": [paper.paper_id for paper in matches],
                            "folders": [paper.folder for paper in matches],
                        }
                    )

        for paper in papers:
            try:
                paper.identifiers.canonical()
            except ValueError:
                report["schema_issues"].append(
                    {"paper_id": paper.paper_id, "folder": paper.folder, "issue": "no canonical identifier"}
                )
            if not paper.folder:
                report["schema_issues"].append(
                    {"paper_id": paper.paper_id, "folder": "", "issue": "folder field is empty"}
                )
            if paper.tier not in (1, 2):
                report["schema_issues"].append(
                    {"paper_id": paper.paper_id, "folder": paper.folder, "issue": f"invalid tier {paper.tier}"}
                )

        inaccessible: dict[Path, OSError] = {}
        for paper in papers:
            folder_path = self.literature_dir / paper.folder if paper.folder else None
            if paper.bibtex and folder_path is not None:
                cite_bib = folder_path / "cite.bib"
                try:
                    handle, _ = open_regular_file(cite_bib)
                    with handle:
                        handle.read(1)
                except OSError as exc:
                    if exc.errno not in ABSENT_ERRNOS and not isinstance(exc, NotRegularFileError):
                        inaccessible[cite_bib] = exc
                    else:
                        report["missing_files"].append(
                            {"paper_id": paper.paper_id, "folder": paper.folder, "issue": "cite.bib missing"}
                        )
            if paper.tier == 2 and folder_path is not None:
                found = path_kind(folder_path)
                if found.error is not None:
                    inaccessible[folder_path] = found.error
                elif not found.is_dir:
                    report["missing_files"].append(
                        {"paper_id": paper.paper_id, "folder": paper.folder, "issue": "directory missing"}
                    )
                else:
                    try:
                        with os.scandir(folder_path) as entries:
                            empty = next(entries, None) is None
                    except (FileNotFoundError, NotADirectoryError):
                        report["missing_files"].append(
                            {"paper_id": paper.paper_id, "folder": paper.folder, "issue": "directory missing"}
                        )
                    except OSError as exc:
                        inaccessible[folder_path] = exc
                    else:
                        if empty:
                            report["missing_files"].append(
                                {"paper_id": paper.paper_id, "folder": paper.folder, "issue": "directory is empty"}
                            )

        found = path_kind(self.literature_dir)
        if found.error is not None:
            inaccessible[self.literature_dir] = found.error
        elif found.is_dir:
            known = {paper.folder for paper in papers if paper.folder}
            for paper in papers:
                known.update(folder for folder in paper.old_folders if folder)
            listing_errors: list[tuple[Path, OSError]] = []
            for entry in directory_entries(self.literature_dir, listing_errors):
                if entry.name in known or entry.name.endswith(".partial") or entry.name.startswith("."):
                    continue
                entry_kind = path_kind(entry, follow_symlinks=False)
                if entry_kind.error is not None:
                    inaccessible[entry] = entry_kind.error
                elif entry_kind.is_dir:
                    report["orphan_folders"].append(entry.name)
            for directory, error in listing_errors:
                if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
                    inaccessible[directory] = error

        report["inaccessible_paths"] = [
            f"{path.relative_to(self.paths.root).as_posix()!r} could not be accessed "
            f"({inspection_reason(error)})."
            for path, error in sorted(inaccessible.items())
        ]

        if inspire_client is not None:
            await self._check_latent_duplicates(papers, inspire_client, report)

        buckets = (
            "direct_duplicates", "latent_duplicates", "missing_files",
            "inaccessible_paths", "orphan_folders", "schema_issues",
        )
        problems = sum(len(report[bucket]) for bucket in buckets)
        report["ok"] = problems == 0
        if problems:
            parts = [f"{len(report[bucket])} {bucket.replace('_', ' ')}" for bucket in buckets if report[bucket]]
            report["summary"] = f"{problems} issue(s) across {len(papers)} papers: " + ", ".join(parts)
        else:
            report["summary"] = f"OK: {len(papers)} papers, no issues found."
        return report

    async def _check_latent_duplicates(
        self,
        papers: list[Paper],
        inspire_client: Any,
        report: dict[str, Any],
    ) -> None:
        for paper in papers:
            if not paper.identifiers.arxiv_id or paper.identifiers.inspire_texkey:
                continue
            try:
                resolved = await inspire_client.fetch_by_arxiv(paper.identifiers.arxiv_id)
            except Exception as exc:  # pragma: no cover - depends on optional client behavior.
                report["latent_duplicates"].append(
                    {
                        "paper_id": paper.paper_id,
                        "folder": paper.folder,
                        "issue": f"could not resolve via INSPIRE: {exc}",
                    }
                )
                continue
            texkey = resolved.identifiers.inspire_texkey
            if not texkey:
                continue
            for other in papers:
                if other.paper_id != paper.paper_id and other.identifiers.inspire_texkey == texkey:
                    report["latent_duplicates"].append(
                        {
                            "field": "inspire_texkey",
                            "value": texkey,
                            "arxiv_only_paper_id": paper.paper_id,
                            "indexed_paper_id": other.paper_id,
                            "folders": [paper.folder, other.folder],
                        }
                    )
                    break

    def _apply_projection(self, row: dict[str, Any]) -> None:
        projection = row.get("_projection") or {}
        old_folder = projection.get("old_folder")
        new_folder = projection.get("new_folder")
        if old_folder and new_folder and old_folder != new_folder:
            self.move_projection_folder(str(old_folder), str(new_folder))
        bibtex = row.get("bibtex") or ""
        if projection.get("write_bibtex") and bibtex:
            self._write_cite_bib(str(row["folder"]), str(bibtex))
        self.regenerate_references_bib()

    def rebuild_bibliography(self) -> None:
        """Write the bibliography the catalog's rows derive: each paper's
        ``cite.bib`` that does not already hold its row's BibTeX, then the
        consolidated ``literature/references.bib``.

        The sharing install writes paper rows through the store's bulk helpers
        rather than this catalog, so it calls this when finishing the install
        (`sharing.md` §"Recovery").
        """
        for row in self.store.list_papers():
            bibtex = str(row.get("bibtex") or "")
            folder = str(row.get("folder") or "")
            if not bibtex or not folder:
                continue
            try:
                current = (self.literature_dir / folder / "cite.bib").read_text(encoding="utf-8")
            except (FileNotFoundError, NotADirectoryError):
                current = None
            if current != bibtex:
                self._write_cite_bib(folder, bibtex)
        self.regenerate_references_bib()

    def _write_cite_bib(self, folder: str, bibtex: str) -> None:
        """Write a paper's ``cite.bib`` atomically, creating its folder."""
        folder_path = self.literature_dir / folder
        folder_path.mkdir(parents=True, exist_ok=True)
        tmp = folder_path / "cite.bib.tmp"
        tmp.write_text(bibtex, encoding="utf-8")
        os.replace(tmp, folder_path / "cite.bib")

    def regenerate_references_bib(self) -> Path:
        """Rebuild the consolidated ``literature/references.bib`` from the catalog.

        One BibTeX entry per registered paper, deduplicated by cite key (first
        occurrence wins), written atomically. This is the single bibliography
        the scaffolded LaTeX templates cite, kept current by the daemon at every
        catalog write (the ``_apply_projection`` chokepoint). Returns the path.

        Per-write regeneration is acceptable at the current catalog scale; batch
        the rebuild behind a dirty flag if large libraries make it a hotspot.
        """
        rows = self.store.list_papers()
        seen: set[str] = set()
        entries: list[str] = []
        for row in rows:
            bibtex = str(row.get("bibtex") or "").strip()
            if not bibtex:
                continue
            match = re.match(r"@\w+\s*\{\s*([^,\s]+)", bibtex)
            if match is not None:
                key = match.group(1)
                if key in seen:
                    continue
                seen.add(key)
            entries.append(bibtex)
        self.literature_dir.mkdir(parents=True, exist_ok=True)
        text = "\n\n".join(entries) + "\n" if entries else ""
        tmp = self.literature_dir / "references.bib.tmp"
        tmp.write_text(text, encoding="utf-8")
        target = self.literature_dir / "references.bib"
        os.replace(tmp, target)
        return target

    def move_projection_folder(self, old_folder: str, new_folder: str) -> None:
        """Move a paper's projection folder after its `paper_key` changed.

        The one place the directory moves. Public because the sharing install
        reaches it too: its literature bulk helper runs inside the write
        transaction and returns the renames for the `finishing` phase to perform
        (`sharing.md` §"Bulk helpers and their order").
        """
        old_path = self.literature_dir / old_folder
        new_path = self.literature_dir / new_folder
        # A folder that could not be inspected is not taken for one that was
        # never there: the move is not answered as done.
        found = path_kind(old_path)
        if found.error is not None:
            raise found.error
        if not found.exists:
            return
        if os.path.exists(new_path):
            raise ConflictError(f"Cannot rename literature folder: target {new_path} already exists.")
        new_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old_path, new_path)


def _coerce_identifiers(identifier: str | Identifiers) -> Identifiers:
    if isinstance(identifier, Identifiers):
        return identifier
    # Upstream parity: catalog update accepts identifier strings (arXiv id, DOI,
    # INSPIRE texkey). Title lookups are unsupported here — surface a
    # friendly error rather than the raw "Cannot interpret identifier" from
    # ``parse_identifier``.
    try:
        return parse_identifier(identifier)
    except ValueError as exc:
        raise ValidationError(
            "title lookup unsupported here — pass an arXiv ID, DOI, "
            "or INSPIRE texkey"
        ) from exc
