"""A fetch by identifier registers a paper the catalogue does not hold.

The row it creates takes the setting **New registrations**
(``capabilities.literature.default_build_policy``), as a registration's does; a
row that exists keeps its build policy and its relevance.

Fake INSPIRE and arXiv clients throughout; no network.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.mcp import lit_tools
from openphysics.service import BackendService


_PAPER_KEY = "Smith:2026abc"


class _FakeInspire:
    async def __aenter__(self) -> "_FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        ids = Identifiers(inspire_texkey=_PAPER_KEY, arxiv_id="2601.00001")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="A paper",
            authors=["Alice Smith"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FakeArxiv:
    async def __aenter__(self) -> "_FakeArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        from pypdf import PdfWriter

        dest.mkdir(parents=True, exist_ok=True)
        pdf = dest / "paper.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        with pdf.open("wb") as handle:
            writer.write(handle)
        return pdf


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _settle(
    service: BackendService, monkeypatch: pytest.MonkeyPatch, *, build_policy: str
) -> BackendService:
    """Enable literature with ``build_policy`` as the registration default, and
    give the capability the fake clients."""
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"enabled": True, "default_build_policy": build_policy},
            "latex": {"enabled": False},
        },
    )
    capability = service._literature()
    monkeypatch.setattr(capability, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(capability, "_arxiv_client", lambda: _FakeArxiv())
    return service


@pytest.mark.asyncio
async def test_a_fetch_registers_a_paper_with_the_default_build_policy(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _settle(_service(project_root), monkeypatch, build_policy="do_not_build")

    await lit_tools.lit_fetch_paper(service, identifier=_PAPER_KEY, kind="pdf")

    paper = service.get_paper(_PAPER_KEY)
    assert (paper["tier"], paper["build_policy"]) == (2, "do_not_build")


@pytest.mark.asyncio
async def test_an_extraction_by_identifier_registers_a_paper_with_the_default_build_policy(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _settle(_service(project_root), monkeypatch, build_policy="do_not_build")

    await lit_tools.lit_extract_pdf_text(service, path_or_identifier=_PAPER_KEY)

    paper = service.get_paper(_PAPER_KEY)
    assert (paper["tier"], paper["build_policy"]) == (2, "do_not_build")


@pytest.mark.asyncio
async def test_a_buildable_paper_fetched_again_stays_buildable(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _settle(_service(project_root), monkeypatch, build_policy="buildable")
    service.register_papers([{"identifiers": [_PAPER_KEY], "relevance": "seed"}])
    _settle(service, monkeypatch, build_policy="do_not_build")

    await lit_tools.lit_fetch_paper(service, identifier=_PAPER_KEY, kind="pdf")

    paper = service.get_paper(_PAPER_KEY)
    assert (paper["tier"], paper["build_policy"], paper["relevance"]) == (
        2,
        "buildable",
        "seed",
    )


def test_a_registration_of_a_paper_that_exists_keeps_its_policy(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _settle(_service(project_root), monkeypatch, build_policy="buildable")
    service.register_papers([{"identifiers": [_PAPER_KEY], "relevance": "seed"}])
    _settle(service, monkeypatch, build_policy="do_not_build")

    service.register_papers([{"identifiers": [_PAPER_KEY], "relevance": "seed"}])

    assert service.get_paper(_PAPER_KEY)["build_policy"] == "buildable"


@pytest.mark.asyncio
async def test_an_extraction_by_an_identifier_the_catalog_does_not_hold_registers_it_at_tier_2(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _settle(_service(project_root), monkeypatch, build_policy="buildable")

    text = await lit_tools.lit_extract_pdf_text(service, path_or_identifier=_PAPER_KEY)

    assert text.startswith("Extracted PDF text (first 1 of 1 pages)")
    paper = service.get_paper(_PAPER_KEY)
    assert paper["tier"] == 2
    assert (service.paths.literature_dir / paper["folder"] / "paper.pdf").is_file()
