"""The literature capability over a path the process cannot inspect.

Where nothing being there would let the code fetch again, replace, rename or
take a step as done, a path that could not be inspected is left as it is: the
two downloads raise the error that kept it from being inspected before any
request, the PDF's lookup raises before any fetch, the projection folder's
move raises, and the healed name is not renamed over. With nothing at the
path each does what it does today. Where the agent passed the path (a PDF to
extract, a paper's main file), the refusal says that it could not be
inspected.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.capabilities.literature.arxiv import (
    ArxivClient,
    reclassify_single_file_payload,
)
from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.catalog import LiteratureCatalog
from openphysics.capabilities.literature.pdf import PdfError
from openphysics.errors import OpenPhysicsError, ValidationError
from openphysics.project import ProjectPaths
from openphysics.store import ensure_project
from tests.unit.render.hostile_files import failing_stat, locked, loop, needs_enforced_modes


def _realpath(path: Path) -> Path:
    return Path(os.path.realpath(path))


class _Requests:
    """A stand-in for the client's request: counts, and answers ``content``."""

    def __init__(self, content: bytes) -> None:
        self.calls: list[tuple[str, str]] = []
        self._content = content

    async def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append((method, url))
        return SimpleNamespace(status_code=200, content=self._content)


async def _client(monkeypatch: pytest.MonkeyPatch, content: bytes) -> tuple[ArxivClient, _Requests]:
    client = ArxivClient(user_agent="openphysics/test")
    requests = _Requests(content)
    monkeypatch.setattr(client, "_request", requests)
    return client, requests


@pytest.mark.asyncio
async def test_download_pdf_over_a_pdf_it_cannot_inspect_raises_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-mine")
    client, requests = await _client(monkeypatch, b"%PDF-new")
    try:
        failing_stat(monkeypatch, pdf)
        with pytest.raises(OpenPhysicsError, match="could not be accessed .Input/output error"):
            await client.download_pdf("2601.00001", tmp_path)
    finally:
        await client.aclose()

    monkeypatch.undo()
    assert requests.calls == []
    assert pdf.read_bytes() == b"%PDF-mine"


@pytest.mark.asyncio
async def test_download_pdf_with_nothing_there_fetches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, requests = await _client(monkeypatch, b"%PDF-new")
    try:
        out = await client.download_pdf("2601.00001", tmp_path)
    finally:
        await client.aclose()

    assert len(requests.calls) == 1
    assert out.read_bytes() == b"%PDF-new"


@pytest.mark.asyncio
async def test_download_source_over_a_folder_it_cannot_inspect_raises_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("% edited by the person\n")
    client, requests = await _client(monkeypatch, b"")
    try:
        failing_stat(monkeypatch, source)
        with pytest.raises(OpenPhysicsError, match="could not be accessed .Input/output error"):
            await client.download_source("2601.00001", tmp_path)
    finally:
        await client.aclose()

    monkeypatch.undo()
    assert requests.calls == []
    assert [entry.name for entry in source.iterdir()] == ["main.tex"]
    assert (source / "main.tex").read_text() == "% edited by the person\n"


@pytest.mark.asyncio
async def test_download_source_with_nothing_there_fetches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gzip

    payload = gzip.compress(b"\\documentclass{article}\n\\begin{document}\nx\n\\end{document}\n")
    client, requests = await _client(monkeypatch, payload)
    try:
        source = await client.download_source("2601.00001", tmp_path)
    finally:
        await client.aclose()

    assert len(requests.calls) == 1
    assert any(source.iterdir())


@pytest.mark.asyncio
async def test_download_source_refuses_to_fetch_over_an_unlistable_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chmod,
) -> None:
    from openphysics.errors import OpenPhysicsError

    source = tmp_path / "source"
    source.mkdir()
    held = source / "main.tex"
    held.write_text("% existing source")
    chmod(source, 0o311)
    client, requests = await _client(monkeypatch, b"")
    async with client:
        with pytest.raises(OpenPhysicsError, match="could not be listed \\(Permission denied\\)"):
            await client.download_source("2601.00001", tmp_path)

    assert requests.calls == []
    assert held.read_text() == "% existing source"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["dangling", "loop"])
async def test_download_source_refuses_a_source_link_without_a_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    source = tmp_path / "source"
    source.symlink_to("missing" if kind == "dangling" else "source", target_is_directory=True)
    client, requests = await _client(monkeypatch, b"")
    async with client:
        with pytest.raises(OpenPhysicsError, match="is a link without a reachable target"):
            await client.download_source("2601.00001", tmp_path)
    assert requests.calls == []
    assert source.is_symlink()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["list-only", "stored-main", "nested", "pdf-dir", "pdf-mode"])
async def test_reused_artifact_is_checked_before_catalog_promotion(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, chmod, blocked: str,
) -> None:
    cap = _capability(project_root)
    paper = await cap.catalog.upsert_metadata(Paper(
        identifiers=Identifiers(arxiv_id="2601.00001"), folder="", title="Probe",
        authors=["A"], abstract="", publication_year=2026, bibtex="", relevance="primary", tier=1,
    ))
    await cap.catalog.update_paper(paper.paper_key, main_tex="main.tex")
    folder = cap.catalog.literature_dir / paper.folder
    source = folder / "source"
    source.mkdir(parents=True)
    main = source / "main.tex"
    main.write_text("\\documentclass{article}")
    (source / "appendix.tex").write_text("\\documentclass{article}\\begin{document}")
    pdf = folder / "paper.pdf"
    if blocked == "list-only":
        chmod(source, 0o400)
    elif blocked == "stored-main":
        chmod(main, 0)
    elif blocked == "nested":
        nested = source / "nested"
        nested.mkdir()
        (nested / "table.dat").write_text("data")
        chmod(nested, 0o311)
    elif blocked == "pdf-dir":
        pdf.mkdir()
        (pdf / "held").touch()
    else:
        pdf.write_bytes(b"%PDF")
        chmod(pdf, 0)

    async def upstream(_identifier):
        return Paper.from_store_dict(paper.to_store_dict())

    client, requests = await _client(monkeypatch, b"")
    monkeypatch.setattr(cap, "_resolve_with_fallback", upstream)
    monkeypatch.setattr(cap, "_arxiv_client", lambda: client)
    fetch = cap.fetch_pdf if blocked.startswith("pdf-") else cap.fetch_source
    with pytest.raises(OpenPhysicsError, match="could not be accessed"):
        await fetch(paper.paper_key)

    after = await cap.catalog.find(paper.paper_key)
    assert after is not None
    assert (after.tier, after.main_tex) == (1, "main.tex")
    assert requests.calls == []


@pytest.mark.asyncio
async def test_resolve_equation_names_the_blocked_parent_of_the_source(
    project_root: Path, chmod,
) -> None:
    from openphysics.capabilities.literature.latex import LatexError, resolve_equation

    cap = _capability(project_root)
    paper = await cap.catalog.upsert_metadata(Paper(
        identifiers=Identifiers(arxiv_id="2601.00001"), folder="", title="Probe",
        authors=["A"], abstract="", publication_year=2026, bibtex="", relevance="primary", tier=2,
    ))
    folder = cap.catalog.literature_dir / paper.folder
    (folder / "source").mkdir(parents=True)
    chmod(folder, 0)
    with pytest.raises(LatexError, match="source directory at .* could not be accessed"):
        await resolve_equation(cap.catalog, paper.paper_key, latex_argv=None, label="probe")


@pytest.mark.parametrize("probe", ["latex", "plain", "latex_build"])
@pytest.mark.parametrize("mode", ["unsearchable", "unreadable"])
def test_a_stored_main_tex_that_cannot_be_read_names_the_reason(
    tmp_path: Path, chmod, probe: str, mode: str,
) -> None:
    from openphysics.capabilities.literature.latex import LatexError, _build, _read_main_tex
    from openphysics.capabilities.literature.plain_tex_probe import ProbeFailed, probe_equation_sites

    source = tmp_path / "source"
    source.mkdir()
    main = source / "main.tex"
    main.write_text("\\bye\n")
    chmod(source if mode == "unsearchable" else main, 0)
    message = r"Main tex 'main.tex' could not be accessed \(Permission denied\)\."
    if probe == "plain":
        with pytest.raises(ProbeFailed, match=message):
            probe_equation_sites(source, "main.tex", "/nonexistent/pdftex")
    elif probe == "latex":
        with pytest.raises(LatexError, match=message):
            _read_main_tex(source, "main.tex")
    else:
        with pytest.raises(LatexError, match=message):
            _build(source, "main.tex", ["/nonexistent/pdflatex"])


def test_reclassify_leaves_a_main_tex_it_cannot_inspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "main.txt").write_text("\\input harvmac\n$$ a \\eqno(1) $$\n\\bye\n")
    main = tmp_path / "main.tex"
    main.write_text("% the person's\n")
    failing_stat(monkeypatch, main)

    healed = reclassify_single_file_payload(tmp_path)

    monkeypatch.undo()
    assert healed is None
    assert main.read_text() == "% the person's\n"
    assert (tmp_path / "main.txt").is_file()


def test_reclassify_with_nothing_under_the_healed_name_renames(tmp_path: Path) -> None:
    (tmp_path / "main.txt").write_text("\\input harvmac\n$$ a \\eqno(1) $$\n\\bye\n")

    assert reclassify_single_file_payload(tmp_path) == "main.tex"
    assert (tmp_path / "main.tex").is_file()


def test_move_projection_folder_over_a_folder_it_cannot_inspect_raises(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = LiteratureCatalog(None, project_paths)  # type: ignore[arg-type]
    old = project_paths.literature_dir / "Old_2026"
    old.mkdir(parents=True)
    (old / "cite.bib").write_text("@misc{k}\n")
    failing_stat(monkeypatch, old)

    with pytest.raises(OSError) as raised:
        catalog.move_projection_folder("Old_2026", "New_2026")

    monkeypatch.undo()
    assert raised.value.errno == errno.EIO
    assert (old / "cite.bib").is_file()
    assert not (project_paths.literature_dir / "New_2026").exists()


def test_move_projection_folder_with_nothing_there_does_nothing(
    project_paths: ProjectPaths,
) -> None:
    catalog = LiteratureCatalog(None, project_paths)  # type: ignore[arg-type]

    assert catalog.move_projection_folder("Old_2026", "New_2026") is None
    assert not (project_paths.literature_dir / "New_2026").exists()


def _capability(project_root: Path) -> LiteratureCapability:
    store = ensure_project(project_root)
    return LiteratureCapability(store.paths, store, config=LiteratureConfig(enabled=True))


def _registered(capability: LiteratureCapability, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A paper in folder ``Smith_2026`` for any identifier, and a fetch that
    counts where it would start."""

    async def find(identifier: str) -> Any:
        return SimpleNamespace(folder="Smith_2026")

    fetches: list[str] = []

    async def fetch_pdf(identifier: str) -> dict[str, Any]:
        fetches.append(identifier)
        raise AssertionError("no fetch starts")

    monkeypatch.setattr(capability.catalog, "find", find)
    monkeypatch.setattr(capability, "fetch_pdf", fetch_pdf)
    return fetches


@pytest.mark.asyncio
async def test_the_pdf_lookup_over_a_pdf_it_cannot_inspect_raises_without_a_fetch(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability = _capability(project_root)
    fetches = _registered(capability, monkeypatch)
    pdf = capability.catalog.literature_dir / "Smith_2026" / "paper.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-mine")
    failing_stat(monkeypatch, pdf)

    with pytest.raises(OSError) as raised:
        await capability.extract_pdf_text("2601.00001")

    monkeypatch.undo()
    assert raised.value.errno == errno.EIO
    assert fetches == []
    assert pdf.read_bytes() == b"%PDF-mine"


@pytest.mark.asyncio
async def test_the_pdf_lookup_with_nothing_there_answers_none(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability = _capability(project_root)
    _registered(capability, monkeypatch)

    assert await capability._local_pdf_path("2601.00001") is None


@pytest.mark.asyncio
async def test_a_pdf_path_whose_stat_fails_is_told(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability = _capability(project_root)
    pdf = capability.paths.literature_dir / "Smith_2026" / "paper.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-mine")
    failing_stat(monkeypatch, pdf.resolve())

    with pytest.raises(PdfError) as raised:
        await capability.extract_pdf_text("literature/Smith_2026/paper.pdf")

    assert str(raised.value) == f"PDF {pdf.resolve()} could not be accessed (Input/output error)."


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_pdf_path_in_a_folder_that_cannot_be_searched_is_told(project_root: Path) -> None:
    capability = _capability(project_root)
    folder = capability.paths.literature_dir / "Smith_2026"
    folder.mkdir(parents=True)
    (folder / "paper.pdf").write_bytes(b"%PDF-mine")
    pdf = folder.resolve() / "paper.pdf"

    with locked(folder):
        with pytest.raises(PdfError) as raised:
            await capability.extract_pdf_text("literature/Smith_2026/paper.pdf")

    assert str(raised.value) == f"PDF {pdf} could not be accessed (Permission denied)."


@pytest.mark.asyncio
async def test_a_main_tex_that_could_not_be_inspected_is_told(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability = _capability(project_root)

    async def find(identifier: str) -> Any:
        return SimpleNamespace(folder="Smith_2026", paper_key="Smith:2026")

    monkeypatch.setattr(capability.catalog, "find", find)
    source = capability.catalog.literature_dir / "Smith_2026" / "source"
    source.mkdir(parents=True)
    (source / "ms.tex").write_text("\\documentclass{article}\n")
    failing_stat(monkeypatch, (source / "ms.tex").resolve())

    with pytest.raises(ValidationError) as raised:
        await capability._validated_main_tex("Smith:2026", "ms.tex")

    assert str(raised.value) == "main_tex 'ms.tex' could not be accessed (Input/output error)."


def _plain_tex_row(project_root: Path, engine: str | None) -> Any:
    from openphysics.capabilities.base import CapabilityRegistry
    from openphysics.capabilities.latex import LatexCapability, LatexConfig

    store = ensure_project(project_root)
    registry = CapabilityRegistry()
    registry.register(
        LatexCapability(store.paths, LatexConfig(enabled=True, plain_tex_engine_path=engine))
    )
    capability = LiteratureCapability(
        store.paths, store, config=LiteratureConfig(enabled=True), registry=registry
    )
    return capability._plain_tex_engine_check()


def test_the_plain_tex_engine_row_tells_a_path_that_could_not_be_inspected(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = tmp_path / "tex" / "pdftex"
    failing_stat(monkeypatch, engine)

    row = _plain_tex_row(project_root, str(engine))

    assert row is not None
    assert row.status == "warning"
    assert row.remedy is None
    assert row.message == (
        f"Plain-TeX engine: {engine} could not be accessed (Input/output error), so "
        "plain-TeX papers (harvmac, phyzzx, bare plain TeX) cannot be compiled. Most "
        "still index from their source without one."
    )


def test_the_plain_tex_engine_row_inspects_a_tilde_as_its_lookup_expands_it(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    failing_stat(monkeypatch, tmp_path / "tex" / "pdftex")

    row = _plain_tex_row(project_root, "~/tex/pdftex")

    assert row is not None
    assert row.message.startswith(
        "Plain-TeX engine: ~/tex/pdftex could not be accessed (Input/output error), so "
    )


@pytest.mark.parametrize("kind", ["absent", "loop"])
def test_the_plain_tex_engine_row_over_an_absent_or_looping_path_is_todays(
    project_root: Path, tmp_path: Path, kind: str
) -> None:
    engine = tmp_path / "pdftex"
    if kind == "loop":
        loop(engine)

    row = _plain_tex_row(project_root, str(engine))

    assert row is not None
    assert row.message.startswith("No pdftex found, so plain-TeX papers")
    assert row.remedy is not None


def test_the_plain_tex_engine_row_is_absent_where_the_engine_is_found(
    project_root: Path, tmp_path: Path
) -> None:
    engine = tmp_path / "pdftex"
    engine.write_text("#!/bin/sh\n")

    assert _plain_tex_row(project_root, str(engine)) is None


@pytest.mark.asyncio
async def test_a_pdf_path_through_a_loop_of_links_is_not_found(project_root: Path) -> None:
    capability = _capability(project_root)
    folder = capability.paths.literature_dir / "Smith_2026"
    folder.mkdir(parents=True)
    looping = loop(folder / "paper.pdf")

    with pytest.raises(PdfError) as raised:
        await capability.extract_pdf_text("literature/Smith_2026/paper.pdf")

    assert str(raised.value) == f"PDF not found: {_realpath(looping)}"
