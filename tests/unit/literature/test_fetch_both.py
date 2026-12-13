"""``fetch_paper`` with no ``kind``: both artifacts, each on its own.

Tier 2 means the arXiv source tree (the agent reads the .tex) *and* the PDF
(the user reads the paper). The two downloads are independent: one failing
leaves the other's result standing, carried back as a warning rather than an
error. Only both failing is a failure.

Fake network throughout (the ``_FakeInspire`` / ``_FakeArxiv`` idiom); no
LaTeX engine is required.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.arxiv import ArxivError
from openphysics.errors import OpenPhysicsError
from openphysics.service import BackendService


_PAPER_KEY = "Smith:2026abc"
_FOLDER = "Smith_2026abc"
_MINIMAL_TEX = (
    "\\documentclass{article}\n\\begin{document}\n$E = mc^2$\n\\end{document}\n"
)


class _FakeInspire:
    #: Every resolve across every instance this run — the fake is constructed
    #: per call, so the count has to live outside it.
    resolves: list[str] = []

    async def __aenter__(self) -> "_FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        type(self).resolves.append(identifier)
        ids = Identifiers(inspire_texkey=_PAPER_KEY, arxiv_id="2601.00001")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="A paper",
            authors=["Alice"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FakeArxiv:
    """Downloads either artifact; either can be made to fail."""

    def __init__(self, *, source_fails: bool = False, pdf_fails: bool = False) -> None:
        self._source_fails = source_fails
        self._pdf_fails = pdf_fails

    async def __aenter__(self) -> "_FakeArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        if self._source_fails:
            raise ArxivError("arXiv source download failed: HTTP 404", status=404)
        source = dest / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "main.tex").write_text(_MINIMAL_TEX, encoding="utf-8")
        return source

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        if self._pdf_fails:
            raise ArxivError("arXiv PDF download failed: HTTP 404", status=404)
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "paper.pdf"
        out.write_bytes(b"%PDF-1.4 stub\n")
        return out


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={"literature": {"enabled": True}, "latex": {"enabled": False}},
    )
    return service


def _wire(service: BackendService, monkeypatch: pytest.MonkeyPatch, arxiv: _FakeArxiv):
    literature = service._literature()
    monkeypatch.setattr(_FakeInspire, "resolves", [])
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: arxiv)
    return literature


def test_fetch_both_downloads_source_and_pdf(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv())

    result = service.fetch_both(_PAPER_KEY)

    assert result["source_dir"] == f"literature/{_FOLDER}/source"
    assert result["main_tex"] == "main.tex"
    assert result["pdf_path"] == f"literature/{_FOLDER}/paper.pdf"
    assert result["pdf_bytes"] > 0
    assert "warnings" not in result
    # The row snapshot reflects both fetches, not just the last one.
    assert result["paper"]["tier"] == 2
    assert result["paper"]["main_tex"] == "main.tex"
    assert (project_root / "literature" / _FOLDER / "paper.pdf").is_file()
    assert (project_root / "literature" / _FOLDER / "source" / "main.tex").is_file()


def test_source_failure_still_downloads_the_pdf(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paper with no usable source is still worth its PDF: the failure
    degrades to a warning beside the artifact that landed."""
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv(source_fails=True))

    result = service.fetch_both(_PAPER_KEY)

    assert "source_dir" not in result
    assert result["pdf_path"] == f"literature/{_FOLDER}/paper.pdf"
    assert result["warnings"] == [
        "source fetch failed: arXiv source download failed: HTTP 404"
    ]


def test_pdf_failure_still_downloads_the_source(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv(pdf_fails=True))

    result = service.fetch_both(_PAPER_KEY)

    assert result["source_dir"] == f"literature/{_FOLDER}/source"
    assert "pdf_path" not in result
    assert result["warnings"] == [
        "pdf fetch failed: arXiv PDF download failed: HTTP 404"
    ]
    assert result["paper"]["tier"] == 2


def test_both_failing_raises_naming_both_causes(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv(source_fails=True, pdf_fails=True))

    with pytest.raises(OpenPhysicsError) as exc_info:
        service.fetch_both(_PAPER_KEY)

    message = str(exc_info.value)
    assert "source: arXiv source download failed: HTTP 404" in message
    assert "pdf: arXiv PDF download failed: HTTP 404" in message


def test_both_artifacts_ride_one_upstream_resolve(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One identifier names one paper, so the lookup happens once.

    Composing the two public fetches meant each ran its own INSPIRE resolve and
    its own metadata upsert — two round-trips and two writes for one paper."""
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv())

    service.fetch_both(_PAPER_KEY)

    assert _FakeInspire.resolves == [_PAPER_KEY]


def test_refetching_a_paper_writes_no_second_change_log_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog's writes are diff-gated, so a re-fetch that changes nothing
    records nothing. Pinned because the property is what makes a re-fetch a
    safe recovery move rather than a growing audit trail of no-ops."""
    service = _service(project_root)
    _wire(service, monkeypatch, _FakeArxiv())

    service.fetch_both(_PAPER_KEY)
    after_first = service.store.get_change_log(limit=None, target_kinds=["paper"])
    assert after_first, "the first fetch recorded nothing — the test proves nothing"

    service.fetch_both(_PAPER_KEY)
    after_second = service.store.get_change_log(limit=None, target_kinds=["paper"])

    assert after_second == after_first
