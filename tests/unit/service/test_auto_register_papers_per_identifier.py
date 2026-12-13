"""Project text naming N papers registers N papers.

``register_papers`` reads an entry's ``identifiers`` list as *aliases of one
paper* — it resolves them in order and stops at the first that succeeds. The
auto-registration hook passed every identifier extracted from the research
question and conventions as a single entry, so a project text citing three
papers registered exactly one and dropped the rest without an error.

Offline: the network resolver is stubbed, one distinct paper per identifier.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.project import ProjectPaths
from openphysics.service import BackendService


_IDS = ("2601.00001", "2601.00002", "hep-th/9901001")


@pytest.fixture
def stub_resolver(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def _resolve(self: LiteratureCapability, identifier: str) -> Paper:
        calls.append(identifier)
        ids = Identifiers(arxiv_id=identifier)
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title=f"Paper {identifier}",
            authors=["A. Author"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    monkeypatch.setattr(LiteratureCapability, "_resolve_with_fallback", _resolve)
    return calls


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": True}}
    )
    return service


def _arxiv_rows(project_root: Path) -> set[str]:
    with sqlite3.connect(ProjectPaths(project_root).db_path) as conn:
        return {row[0] for row in conn.execute("SELECT arxiv_id FROM papers")}


def test_every_identifier_in_project_text_becomes_its_own_paper(
    project_root: Path, stub_resolver: list[str]
) -> None:
    service = _service(project_root)

    service._auto_register_papers_from_project_text(
        f"Reproduce https://arxiv.org/abs/{_IDS[0]} and compare with {_IDS[1]}.",
        [f"Conventions follow {_IDS[2]}."],
    )

    assert _arxiv_rows(project_root) == set(_IDS)
    # Each identifier is resolved on its own; none is treated as an alias of
    # another and skipped.
    assert sorted(stub_resolver) == sorted(_IDS)


def test_a_single_identifier_still_registers_one_paper(
    project_root: Path, stub_resolver: list[str]
) -> None:
    service = _service(project_root)

    service._auto_register_papers_from_project_text(
        f"Reproduce https://arxiv.org/abs/{_IDS[0]}.", []
    )

    assert _arxiv_rows(project_root) == {_IDS[0]}


def test_a_failing_identifier_does_not_block_the_others(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-paper entries also isolate failures: one unresolvable identifier no
    longer decides the fate of the whole extraction."""
    service = _service(project_root)

    async def _resolve(self: LiteratureCapability, identifier: str) -> Paper:
        if identifier == _IDS[0]:
            raise RuntimeError("upstream rejected this identifier")
        ids = Identifiers(arxiv_id=identifier)
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title=f"Paper {identifier}",
            authors=[],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    monkeypatch.setattr(LiteratureCapability, "_resolve_with_fallback", _resolve)

    service._auto_register_papers_from_project_text(
        f"See {_IDS[0]}, {_IDS[1]} and {_IDS[2]}.", []
    )

    assert _arxiv_rows(project_root) == {_IDS[1], _IDS[2]}
