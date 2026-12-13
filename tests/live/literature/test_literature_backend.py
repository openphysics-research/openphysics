from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper, SearchHit
from openphysics.capabilities.literature.inspire import InspireError
from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _set_citation_result_limit(service: BackendService, limit: int) -> None:
    """Write the citation limit where the capability reads it.

    `LiteratureCapability.config` rebuilds a `LiteratureConfig` from the project
    config on every access, so assigning to the object it returns lands on a
    throwaway. The settings write takes ``-1``, no limit, as it takes a limit.
    """
    service.patch_config_setting(
        path="capabilities", value={"literature": {"citation_result_limit": limit}}
    )


def _enabled_literature_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={"mathematica": {"enabled": False}, "literature": {"enabled": True}},
    )
    return service


def _paper() -> Paper:
    ids = Identifiers(
        inspire_texkey="Smith:2026abc",
        arxiv_id="2601.00001",
        doi="10.1000/demo",
    )
    return Paper(
        identifiers=ids,
        folder=ids.folder_base(),
        title="A useful HEP paper",
        authors=["Alice Smith", "Bob Jones"],
        abstract="A compact test abstract.",
        publication_year=2026,
        tier=1,
    )


def _hit(index: int) -> SearchHit:
    return SearchHit(
        identifiers=Identifiers(inspire_texkey=f"Hit:{index}", arxiv_id=f"2601.{index:05d}"),
        title=f"Hit {index}",
        authors=["Alice Smith"],
        abstract="This is a test abstract, omitted unless include_abstracts=true is passed.",
        publication_year=2026,
        recid=index,
    )


def _write_valid_pdf(path: Path) -> None:
    """Write a parseable 1-page PDF. The stock FakeArxiv writes placeholder
    bytes pypdf cannot open, so extraction tests need a real PDF."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        writer.write(handle)


class FakeInspire:
    def __init__(self, *, miss: bool = False, total: int = 50) -> None:
        self.miss = miss
        self.total = total
        self.search_limits: list[int] = []
        self.sorts: list[str] = []

    async def __aenter__(self) -> "FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        if self.miss:
            raise InspireError("No INSPIRE record", status=404)
        return _paper()

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return "@article{Smith:2026abc,\n  title={A useful HEP paper}\n}\n"

    async def search(
        self, query: str, *, max_results: int = 20, sort: str = "mostcited"
    ) -> tuple[list[SearchHit], int]:
        self.search_limits.append(max_results)
        self.sorts.append(sort)
        return [_hit(index) for index in range(max_results)], self.total

    async def citations(
        self, identifiers: Identifiers, *, max_results: int = -1, progress: object = None
    ) -> tuple[list[SearchHit], int]:
        universe = 4
        cap = universe if max_results < 0 else min(max_results, universe)
        return [_hit(index) for index in range(cap)], universe

    async def references(
        self, identifiers: Identifiers, *, max_results: int = -1
    ) -> tuple[list[SearchHit], int]:
        universe = 3
        cap = universe if max_results < 0 else min(max_results, universe)
        return [_hit(index) for index in range(cap)], universe


class FakeArxiv:
    async def __aenter__(self) -> "FakeArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def fetch_by_arxiv(self, arxiv_id: str) -> Paper:
        ids = Identifiers(arxiv_id=arxiv_id)
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="arXiv-only paper",
            authors=["Carol Lee"],
            abstract="arXiv fallback abstract.",
            publication_year=2026,
            bibtex=f"@misc{{{arxiv_id.replace('/', '_')}}}\n",
            tier=1,
        )

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n")
        return source

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        pdf = dest / "paper.pdf"
        pdf.write_bytes(b"%PDF-1.4\n% test\n")
        return pdf


class FailingArxiv(FakeArxiv):
    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        raise RuntimeError("source unavailable")

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        raise RuntimeError("pdf unavailable")


class ValidPdfArxiv(FakeArxiv):
    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        pdf = dest / "paper.pdf"
        _write_valid_pdf(pdf)
        return pdf


class DivergentInspire(FakeInspire):
    """Resolves any identifier to a row keyed differently than the input — as
    INSPIRE canonicalization can (resolve by a bare arXiv id, get back a record
    carrying only its texkey and a versioned id)."""

    async def resolve(self, identifier: str) -> Paper:
        ids = Identifiers(inspire_texkey="Other:2026xyz", arxiv_id="2601.99999")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="Canonicalized paper",
            authors=["Dana Roe"],
            abstract="Resolved to a different identity.",
            publication_year=2026,
            tier=1,
        )


def test_register_papers_writes_catalog_projection_and_audit(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())

    result = service.register_papers(
        [{"identifiers": ["Smith:2026abc"], "relevance": "Central background paper."}]
    )

    assert result["count"] == 1
    stored = result["registered"][0]["paper"]
    assert stored["paper_key"] == "Smith:2026abc"
    cite_bib = service.paths.literature_dir / stored["folder"] / "cite.bib"
    assert "Smith:2026abc" in cite_bib.read_text(encoding="utf-8")
    changes = service.store.get_change_log(limit=None)
    paper_register = next(change for change in changes if change.operation == "paper_register")
    assert paper_register.target_kind == "paper"
    assert paper_register.node_id is None
    assert paper_register.target_label_snapshot == "Smith:2026abc"


def test_register_papers_reports_tier_two_fetch_failures(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: FailingArxiv())

    result = service.register_papers(
        [{"identifiers": ["Smith:2026abc"], "relevance": "Central background paper.", "tier": 2}]
    )

    assert result["count"] == 1
    assert result["fetch_failure_count"] == 1
    assert result["fetch_failures"][0]["stage"] == "source_and_pdf"
    assert result["fetch_failures"][0]["paper_key"] == "Smith:2026abc"
    assert "source unavailable" in result["registered"][0]["fetch_error"]
    assert service.get_paper("Smith:2026abc")["paper_key"] == "Smith:2026abc"


def test_search_payload_reports_truncation_against_upstream_total(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    fake = FakeInspire(total=50)
    monkeypatch.setattr(literature, "_inspire_client", lambda: fake)

    result = service.search_inspire("hep", max_results=8)

    # max_results flows through unclamped; default sort is mostcited.
    assert fake.search_limits[-1] == 8
    assert fake.sorts[-1] == "mostcited"
    assert result["shown_count"] == 8
    assert result["total_count"] == 50
    assert result["omitted_count"] == 42
    assert result["truncated"] is True
    assert "abstract" not in result["hits"][0]
    assert "abstract_snippet" not in result["hits"][0]

    service.search_inspire("hep", max_results=8, sort="mostrecent")
    assert fake.sorts[-1] == "mostrecent"


def test_search_payload_includes_full_abstract_when_requested(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    fake = FakeInspire(total=1)
    monkeypatch.setattr(literature, "_inspire_client", lambda: fake)

    result = service.search_inspire("hep", max_results=1, include_abstracts=True)

    assert result["hits"][0]["abstract"] == _hit(0).abstract
    assert "abstract_snippet" not in result["hits"][0]


def test_search_complete_result_is_not_marked_truncated(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    fake = FakeInspire(total=3)
    monkeypatch.setattr(literature, "_inspire_client", lambda: fake)

    result = service.search_inspire("hep", max_results=8)

    assert result["shown_count"] == 8
    assert result["total_count"] == 8  # total clamped up to shown when fake under-reports
    assert result["truncated"] is False


def test_citation_payload_limits_can_be_disabled(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    fake = FakeInspire()

    # The write invalidates the capability registry, so the capability to patch
    # is the one that exists after it.
    _set_citation_result_limit(service, 2)
    monkeypatch.setattr(service._literature(), "_inspire_client", lambda: fake)
    citations = service.get_citations("Smith:2026abc")

    assert citations["total_count"] == 4
    assert citations["shown_count"] == 2
    assert citations["omitted_count"] == 2
    assert citations["truncated"] is True

    _set_citation_result_limit(service, -1)
    monkeypatch.setattr(service._literature(), "_inspire_client", lambda: fake)
    all_citations = service.get_citations("Smith:2026abc")

    assert all_citations["shown_count"] == 4
    assert all_citations["truncated"] is False


def test_arxiv_fallback_creates_degraded_row_and_rejects_inspire_graph(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire(miss=True))
    monkeypatch.setattr(literature, "_arxiv_client", lambda: FakeArxiv())

    result = service.register_papers(
        [{"identifiers": ["2601.00001"], "relevance": "arXiv-only fallback."}]
    )

    assert result["count"] == 1
    stored = result["registered"][0]["paper"]
    assert stored["paper_key"] == "2601.00001"
    assert stored["identifiers"] == {"arxiv_id": "2601.00001"}
    with pytest.raises(ValidationError, match="arXiv-only"):
        service.get_citations("2601.00001")


def test_fetch_source_records_fetch_operation(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: FakeArxiv())

    result = service.fetch_source("Smith:2026abc")

    assert result["main_tex"] == "main.tex"
    assert result["paper"]["tier"] == 2
    changes = service.store.get_change_log(limit=None)
    assert any(change.operation == "paper_fetch_source" for change in changes)


def test_pdf_extraction_rejects_paths_outside_literature(project_root: Path) -> None:
    service = _enabled_literature_service(project_root)
    outside = project_root / "outside.pdf"
    outside.write_bytes(b"%PDF-1.4\n")

    with pytest.raises(ValidationError, match="literature"):
        service.extract_pdf_text(str(outside))


def test_extract_pdf_text_accepts_local_literature_path(project_root: Path) -> None:
    service = _enabled_literature_service(project_root)
    pdf = service.paths.literature_dir / "some_paper" / "paper.pdf"
    _write_valid_pdf(pdf)

    result = service.extract_pdf_text(str(pdf))

    assert result["page_count"] == 1
    assert result["extracted_pages"] == 1


def test_extract_pdf_text_full_auto_fetches_unregistered_identifier(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: ValidPdfArxiv())

    # No prior register/fetch: the identifier is resolved, registered, and its
    # PDF downloaded by the auto-fetch seam, then extracted.
    result = service.extract_pdf_text("Smith:2026abc")

    assert result["page_count"] == 1
    assert "text" in result
    paper = service.get_paper("Smith:2026abc")
    assert paper["tier"] == 2
    pdf = service.paths.literature_dir / paper["folder"] / "paper.pdf"
    assert pdf.is_file()


def test_extract_pdf_text_fetches_when_registered_pdf_missing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: ValidPdfArxiv())

    service.register_papers([{"identifiers": ["Smith:2026abc"], "relevance": "Background."}])
    paper = service.get_paper("Smith:2026abc")
    pdf = service.paths.literature_dir / paper["folder"] / "paper.pdf"
    assert not pdf.exists()  # tier-1 registration downloads no PDF

    result = service.extract_pdf_text("Smith:2026abc")

    assert result["page_count"] == 1
    assert pdf.is_file()


def test_extract_pdf_text_uses_local_pdf_without_fetch(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: FakeInspire())

    service.register_papers([{"identifiers": ["Smith:2026abc"], "relevance": "Background."}])
    paper = service.get_paper("Smith:2026abc")
    _write_valid_pdf(service.paths.literature_dir / paper["folder"] / "paper.pdf")

    # Any fetch would raise (download_pdf unavailable); success proves the
    # local-first check short-circuits the auto-fetch seam, with no network.
    monkeypatch.setattr(literature, "_arxiv_client", lambda: FailingArxiv())
    result = service.extract_pdf_text("Smith:2026abc")

    assert result["page_count"] == 1


def test_extract_pdf_text_survives_identifier_canonicalized_on_resolve(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _enabled_literature_service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: DivergentInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: ValidPdfArxiv())

    # The looked-up string ("2601.00001") is absent from the resolved row's
    # identifiers, so re-resolving by it after the fetch would miss. Extraction
    # still succeeds because the path comes from the fetch result, not a second
    # lookup by the original identifier.
    result = service.extract_pdf_text("2601.00001")

    assert result["page_count"] == 1
    assert service.get_paper("Other:2026xyz")["tier"] == 2


def test_empty_citation_intersection_inputs_are_rejected(project_root: Path) -> None:
    service = _enabled_literature_service(project_root)

    with pytest.raises(ValidationError, match="at least one"):
        service.find_papers_citing_all([])
    with pytest.raises(ValidationError, match="at least one"):
        service.find_papers_cited_by_all([])
