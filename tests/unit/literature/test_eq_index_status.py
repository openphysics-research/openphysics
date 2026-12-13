"""Whether a paper's equations can be indexed is decided once, at fetch time.

``fetch_source`` already compiles the paper under the equation probe to prewarm
the eqmap cache. That compile is the only place that knows whether indexing is
possible at all, and its verdict used to be discarded with the call: a paper
whose e-print carried no ``.tex`` reached the catalog as an ordinary tier-2 row
with a NULL ``main_tex``, and the first sign of trouble was a
``lit.resolve_equation`` failure much later. The verdict is now persisted on the
row as ``eq_index_status`` and read back by every surface that renders a paper.

Fake network throughout (the ``_FakeInspire`` / ``_FakeArxiv`` idiom from
``fetch-source-prewarm``); no LaTeX engine is required — the tests that need a
failed index get it from a disabled LaTeX capability or a source tree with no
``.tex``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.latex import (
    LatexError,
    resolve_equation as resolve_equation_impl,
)
from openphysics.errors import NotFoundError, ValidationError
from openphysics.service import BackendService


_PAPER_KEY = "Smith:2026abc"
_FOLDER = "Smith_2026abc"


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
            authors=["Alice"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FakeArxiv:
    """Writes a caller-chosen set of files into ``<dest>/source/``, and a stub
    PDF beside them (a tier-2 fetch downloads both artifacts)."""

    def __init__(self, files: dict[str, str]) -> None:
        self._files = files

    async def __aenter__(self) -> "_FakeArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "paper.pdf"
        out.write_bytes(b"%PDF-1.4 stub\n")
        return out

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        source.mkdir(parents=True, exist_ok=True)
        for name, body in self._files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        return source


class _ShortCircuitArxiv(_FakeArxiv):
    """Mirrors the real ``download_source``: a non-empty ``source/`` is returned
    as it stands, so a re-fetch never replaces what is already on disk."""

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        if source.exists() and any(source.iterdir()):
            return source
        return await super().download_source(arxiv_id, dest)


_MINIMAL_TEX = (
    "\\documentclass{article}\n\\begin{document}\n$E = mc^2$\n\\end{document}\n"
)


def _service(project_root: Path, *, latex_enabled: bool = False) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"enabled": True},
            "latex": {"enabled": latex_enabled},
            "mathematica": {"enabled": False},
        },
    )
    return service


def _wire(
    service: BackendService, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
):
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: _FakeArxiv(files))
    return literature


# --- The status is computed at fetch time and persisted ----------------------


def test_source_without_any_tex_records_no_tex_source(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tier-2 row with a NULL main_tex and, until now, nothing on the row
    saying why."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "an unclassified payload"})

    result = service.fetch_source(_PAPER_KEY)

    assert result["main_tex"] is None
    assert result["eq_index_status"] == "no_tex_source"
    assert result["eqmap_prewarmed"] is False
    # Persisted, not just returned: a later reader sees it without re-fetching.
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "no_tex_source"


def test_tex_source_without_a_latex_engine_records_latex_unavailable(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A usable source tree that simply could not be compiled here — a distinct
    fact from "this paper has no source to index"."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})

    result = service.fetch_source(_PAPER_KEY)

    assert result["main_tex"] == "main.tex"
    assert result["eq_index_status"] == "latex_unavailable"
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "latex_unavailable"


def test_compile_failure_records_its_first_cause(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded reason carries the cause, bounded to one line — the value is
    read back into listings and error text."""
    service = _service(project_root, latex_enabled=True)
    literature = _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    monkeypatch.setattr(literature, "_latex_argv", lambda: ["/usr/bin/pdflatex"])

    async def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        # A LaTeX diagnostic arrives with the engine's own line breaks in it;
        # the status is a column value, so the recorded reason must not.
        raise LatexError(
            "LaTeX could not compile 'main.tex': missing TeX file(s)\n"
            "jheppub.sty.\n"
            "The paper compiles on arXiv against a full TeX Live;\n"
            "install it."
        )

    monkeypatch.setattr(
        "openphysics.capabilities.literature.latex.resolve_equation", _boom
    )

    result = service.fetch_source(_PAPER_KEY)

    status = result["eq_index_status"]
    assert status.startswith("compile_failed:")
    assert "jheppub.sty" in status
    assert "\n" not in status
    # Only the first cause, not the whole diagnostic.
    assert "TeX Live" not in status
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == status


# --- resolve_equation quotes the recorded reason ------------------------------


def _no_engine() -> list[str]:
    """An engine provider naming a path that is not there.

    The resolver calls it only where a compile probe is taken, so a paper the
    scan verifies never touches it and a paper that needs the probe fails on the
    absent binary — which is the state these catalog-side tests exercise.
    """
    return ["/nonexistent/pdflatex"]


def _resolve_directly(service: BackendService, **kwargs) -> None:
    """Call the resolver implementation with a deliberately absent engine.

    Goes around ``LiteratureCapability.resolve_equation`` (which requires an
    enabled LaTeX capability before reaching the resolver) so the catalog-side
    failure paths are exercised without an engine on the host.
    """
    asyncio.run(
        resolve_equation_impl(
            service._literature().catalog,
            _PAPER_KEY,
            latex_argv=_no_engine,
            **kwargs,
        )
    )


def _resolve_scan(service: BackendService, **kwargs) -> dict:
    """The same call, returning the response rather than discarding it."""
    return asyncio.run(
        resolve_equation_impl(
            service._literature().catalog,
            _PAPER_KEY,
            latex_argv=_no_engine,
            **kwargs,
        )
    )


def test_no_tex_source_failure_quotes_the_status_and_names_the_fallback(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "not source"})
    service.fetch_source(_PAPER_KEY)

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert "no_tex_source" in message
    assert "lit.extract_pdf_text" in message
    assert "lit.update_paper" in message
    # The old text named a tool that does not exist.
    assert "fetch_source" not in message


def test_compile_failure_path_quotes_the_recorded_status(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row that failed to index at fetch time carries the reason forward into
    the next resolution attempt, whatever that attempt happens to hit."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "latex_unavailable"

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert "latex_unavailable" in message
    assert "lit.extract_pdf_text" in message


def test_tier_one_error_names_the_real_tool(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`fetch_source` is not a tool an agent can call; `lit.fetch_paper` is."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "tier-1 row.", "tier": 1}]
    )

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert "lit.fetch_paper" in message
    assert "auto_promote" in message
    assert "Run fetch_source" not in message


def test_ready_status_is_not_quoted_over_a_live_failure(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `ready` row that fails now fails for a new reason; quoting `'ready'`
    would contradict the failure it is attached to."""
    service = _service(project_root, latex_enabled=True)
    literature = _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    monkeypatch.setattr(literature, "_latex_argv", lambda: ["/usr/bin/pdflatex"])

    async def _ok(*args, **kwargs):  # type: ignore[no-untyped-def]
        return {"records": []}

    monkeypatch.setattr(
        "openphysics.capabilities.literature.latex.resolve_equation", _ok
    )
    assert service.fetch_source(_PAPER_KEY)["eq_index_status"] == "ready"

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert "LaTeX executable not found" in message
    assert "recorded as" not in message


# --- The escape hatch: main_tex on lit.update_paper ---------------------------


def _set_main_tex(service: BackendService, value: str) -> dict:
    return asyncio.run(
        service._literature().update_paper(_PAPER_KEY, main_tex=value)
    )


def test_update_paper_sets_a_main_tex_that_exists_under_source(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(
        service,
        monkeypatch,
        {"main.txt": "unclassified", "sub/ms.tex": _MINIMAL_TEX},
    )
    service.fetch_source(_PAPER_KEY)

    updated = _set_main_tex(service, "sub/ms.tex")

    assert updated["main_tex"] == "sub/ms.tex"
    assert service.get_paper(_PAPER_KEY)["main_tex"] == "sub/ms.tex"


def test_update_paper_accepts_a_source_prefixed_path(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path the agent reads off `Source dir:` starts with `source/`."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "unclassified", "ms.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)

    assert _set_main_tex(service, "source/ms.tex")["main_tex"] == "ms.tex"


def test_update_paper_rejects_a_file_that_is_not_in_the_source_tree(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "unclassified"})
    service.fetch_source(_PAPER_KEY)

    with pytest.raises(ValidationError, match="does not exist"):
        _set_main_tex(service, "nosuch.tex")


def test_update_paper_rejects_an_escaping_path(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)

    with pytest.raises(ValidationError, match="outside"):
        _set_main_tex(service, "../../etc/passwd")


def test_update_paper_rejects_main_tex_before_any_source_is_downloaded(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "tier-1 row.", "tier": 1}]
    )

    with pytest.raises(ValidationError, match="no downloaded source tree"):
        _set_main_tex(service, "main.tex")


def test_update_paper_main_tex_on_an_unknown_paper_raises_not_found(
    project_root: Path,
) -> None:
    service = _service(project_root)

    with pytest.raises(NotFoundError):
        asyncio.run(
            service._literature().update_paper("Nobody:2026zzz", main_tex="main.tex")
        )


# --- The lazy re-detection heals a row fetched under the old classifier -------


def test_resolve_equation_redetects_main_tex_when_the_row_has_none(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paper fetched before the classifier fix has a NULL main_tex. Once its
    source is re-fetched and a `.tex` is present, the next resolution finds it
    and writes it back — no manual `lit.update_paper` needed."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "unclassified"})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["main_tex"] is None

    # The re-fetch under the fixed classifier: the same e-print, now named .tex.
    source_dir = project_root / "literature" / _FOLDER / "source"
    (source_dir / "main.tex").write_text(_MINIMAL_TEX, encoding="utf-8")

    # Reaches the compile step (and fails there, on the absent engine) rather
    # than refusing on the empty main_tex.
    with pytest.raises(LatexError, match="LaTeX executable not found"):
        _resolve_directly(service, label="eq:1")

    assert service.get_paper(_PAPER_KEY)["main_tex"] == "main.tex"


def test_resolve_equation_heal_moves_the_recorded_index_status(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heal writes `main_tex`; leaving `no_tex_source` beside it describes a
    source tree this paper no longer has, and every listing quotes it."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "unclassified"})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "no_tex_source"

    source_dir = project_root / "literature" / _FOLDER / "source"
    (source_dir / "main.tex").write_text(_MINIMAL_TEX, encoding="utf-8")

    with pytest.raises(LatexError):
        _resolve_directly(service, label="eq:1")

    status = service.get_paper(_PAPER_KEY)["eq_index_status"]
    assert status != "no_tex_source"
    assert status.startswith("compile_failed:")


def test_update_paper_main_tex_moves_the_recorded_index_status(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same row, the manual route: naming the root file is a new judgement about
    whether this paper can be indexed, so the fetch-time verdict is re-derived."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.txt": "an accompanying note"})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "no_tex_source"

    # The root file the agent identified itself, in a place the detector's
    # scoring did not reach at fetch time.
    source_dir = project_root / "literature" / _FOLDER / "source" / "sub"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "ms.tex").write_text(_MINIMAL_TEX, encoding="utf-8")

    updated = _set_main_tex(service, "sub/ms.tex")

    assert updated["eq_index_status"] == "latex_unavailable"
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "latex_unavailable"


# --- A re-fetch heals a misfiled single-file payload in place ------------------


def test_refetch_reclassifies_a_misfiled_single_file_payload(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`download_source` returns a non-empty `source/` untouched, so a re-fetch
    could never replace the `main.txt` an older classifier wrote — the row stayed
    NULL forever. The re-fetch now re-runs the classifier over the tree on disk."""
    from openphysics.capabilities.literature import capability as capability_module

    service = _service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    # The payload is TeX; the old classifier is what misfiled it as `main.txt`.
    monkeypatch.setattr(
        literature,
        "_arxiv_client",
        lambda: _ShortCircuitArxiv({"main.txt": _MINIMAL_TEX}),
    )

    # The first fetch is the old build's: it left the tree misfiled.
    healing = [False]
    real_heal = capability_module.reclassify_single_file_payload
    monkeypatch.setattr(
        capability_module,
        "reclassify_single_file_payload",
        lambda source_dir: real_heal(source_dir) if healing[0] else None,
    )

    first = service.fetch_source(_PAPER_KEY)
    assert first["main_tex"] is None
    assert first["eq_index_status"] == "no_tex_source"

    healing[0] = True
    second = service.fetch_source(_PAPER_KEY)

    source_dir = project_root / "literature" / _FOLDER / "source"
    assert (source_dir / "main.tex").is_file()
    assert not (source_dir / "main.txt").exists()
    assert second["main_tex"] == "main.tex"
    assert second["eq_index_status"] == "latex_unavailable"
    assert service.get_paper(_PAPER_KEY)["main_tex"] == "main.tex"


def test_refetch_leaves_a_genuinely_non_tex_payload_alone(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heal is a re-classification, not a rename-everything: a payload that
    is not TeX keeps its name and the row keeps its recorded reason."""
    service = _service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(
        literature,
        "_arxiv_client",
        lambda: _ShortCircuitArxiv({"main.txt": "An accompanying note, no source.\n"}),
    )

    service.fetch_source(_PAPER_KEY)
    second = service.fetch_source(_PAPER_KEY)

    source_dir = project_root / "literature" / _FOLDER / "source"
    assert (source_dir / "main.txt").is_file()
    assert not (source_dir / "main.tex").exists()
    assert second["main_tex"] is None
    assert second["eq_index_status"] == "no_tex_source"


# --- register_papers reports the row the fetch left behind --------------------


def test_register_tier2_reports_the_post_fetch_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The snapshot used to be taken before the inline fetch, so a tier-2
    registration reported tier 1 with no main_tex — the opposite of what the
    call had just done."""
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})

    result = service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "seed paper.", "tier": 2}]
    )

    assert result["count"] == 1
    entry = result["registered"][0]
    assert entry["status"] == "downloaded_both"
    assert entry["paper"]["tier"] == 2
    assert entry["paper"]["main_tex"] == "main.tex"
    assert entry["paper"]["eq_index_status"] == "latex_unavailable"


def test_register_tier1_still_reports_the_registered_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})

    result = service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "background.", "tier": 1}]
    )

    entry = result["registered"][0]
    assert entry["status"] == "registered"
    assert entry["paper"]["paper_key"] == _PAPER_KEY
    assert entry["paper"]["tier"] == 1
    assert entry["paper"]["eq_index_status"] is None


# --- The verdict is re-decided by any later build ------------------------------
#
# The field used to be written only when `main_tex` healed, so a paper that
# failed its fetch-time prewarm on a missing TeX package kept that failure
# string forever once the package was installed: the row read
# `compile_failed: … missing TeX file(s) …` while the paper indexed fine. One
# project held 15 papers in exactly that state, 2,798 equations indexed between
# them. Every build that settles a verdict now writes it.


def _stage_fixture(project_root: Path, fixture: str) -> None:
    """Drop a fixture paper's source and PDF into this paper's folder."""
    import shutil

    fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "papers" / fixture
    folder = project_root / "literature" / _FOLDER
    source = folder / "source"
    if source.exists():
        shutil.rmtree(source)
    shutil.copytree(fixtures / "source", source)
    if (fixtures / "paper.pdf").is_file():
        shutil.copy(fixtures / "paper.pdf", folder / "paper.pdf")


def test_a_successful_build_replaces_a_stale_failure(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The absorbed staleness bug, in the direction it was reported.

    The row records a compile failure at fetch time. The environment is then
    repaired — here by the source becoming indexable at all — and a later
    resolve with the SAME `main_tex` succeeds. The row must follow.
    """
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "latex_unavailable"

    # The repaired state: a paper whose source scan verifies against its PDF,
    # under the same recorded main_tex, with LaTeX still disabled.
    _stage_fixture(project_root, "plain-literal")

    result = asyncio.run(
        resolve_equation_impl(
            service._literature().catalog,
            _PAPER_KEY,
            latex_argv=_no_engine,
            file_line="main.tex:8",
        )
    )

    assert [record["number"] for record in result["records"]] == ["1.1"]
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"


def test_a_cache_hit_does_not_rewrite_the_recorded_status(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only builds write. A cache-hit resolve re-verifies nothing, so it has no
    verdict of its own and must not overwrite the one on the row."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    _stage_fixture(project_root, "plain-literal")

    _resolve_scan(service, file_line="main.tex:8")
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"

    # Hand-write a status the build would never produce, then resolve again off
    # the warm cache: the row must be untouched.
    asyncio.run(
        service._literature().catalog.update_paper(
            _PAPER_KEY, eq_index_status="compile_failed: stale", audit_operation="test"
        )
    )
    second = _resolve_scan(service, file_line="main.tex:8")

    assert second["cache_hit"] is True
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "compile_failed: stale"


def test_a_failing_build_records_its_cause_without_a_main_tex_heal(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other direction: a row reading `ready` whose next build fails records
    the failure, with `main_tex` unchanged throughout."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    _stage_fixture(project_root, "plain-literal")
    _resolve_scan(service, file_line="main.tex:8")
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"

    # The paper's PDF disappears, so the scan can no longer be verified and no
    # probe can serve a plain-TeX paper.
    (project_root / "literature" / _FOLDER / "paper.pdf").unlink()
    (project_root / "literature" / _FOLDER / "source" / "main.tex").write_text(
        "\\magnification=1200\n$$ a \\eqno(1.1) $$\n\\bye\n", encoding="utf-8"
    )

    with pytest.raises(LatexError):
        _resolve_scan(service, file_line="main.tex:2")

    assert (
        service.get_paper(_PAPER_KEY)["eq_index_status"]
        == "index_unverified:pdf_missing"
    )
    assert service.get_paper(_PAPER_KEY)["main_tex"] == "main.tex"


# --- The new status values ------------------------------------------------------


def test_a_plain_tex_paper_the_scan_cannot_read_records_unsupported(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The PDF prints equation numbers and the source uses an idiom the scanner
    does not recognize — a different fact from the two derivations disagreeing."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    _stage_fixture(project_root, "plain-literal")
    # Keep the PDF (which prints four tags) but replace the source with prose
    # carrying plain-TeX evidence and no numbering the scanner reads.
    (project_root / "literature" / _FOLDER / "source" / "main.tex").write_text(
        "\\magnification=1200\nNo recognizable numbering here.\n\\bye\n",
        encoding="utf-8",
    )

    with pytest.raises(LatexError, match="unsupported"):
        _resolve_scan(service, file_line="main.tex:2")

    assert (
        service.get_paper(_PAPER_KEY)["eq_index_status"]
        == "plain_tex_index_unsupported"
    )


def test_an_unclassifiable_source_records_format_unknown(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": "Neither LaTeX nor plain TeX.\n"})

    assert service.fetch_source(_PAPER_KEY)["eq_index_status"] == "format_unknown"
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "format_unknown"


def test_the_format_unknown_error_names_the_escape_hatches(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": "Neither LaTeX nor plain TeX.\n"})
    service.fetch_source(_PAPER_KEY)

    with pytest.raises(LatexError) as excinfo:
        _resolve_scan(service, label="eq:1")

    message = str(excinfo.value)
    assert "could not be classified as LaTeX or plain TeX" in message
    assert "lit.update_paper" in message
    assert "lit.extract_pdf_text" in message


def test_a_plain_tex_paper_with_no_pdf_records_pdf_missing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The remediable status: the index was built but the artifact that would
    verify it has not been downloaded. One call completes it."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    _stage_fixture(project_root, "plain-literal")
    (project_root / "literature" / _FOLDER / "paper.pdf").unlink()

    with pytest.raises(LatexError) as excinfo:
        _resolve_scan(service, file_line="main.tex:8")

    assert "kind='pdf'" in str(excinfo.value)
    assert (
        service.get_paper(_PAPER_KEY)["eq_index_status"]
        == "index_unverified:pdf_missing"
    )


# --- The lazy engine provider keeps the exception mapping ------------------------


def test_a_latex_paper_without_an_engine_still_records_latex_unavailable(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression the lazy provider could have broken.

    The provider is now called from inside the resolver rather than before it,
    and its `ValidationError` must still reach the prewarm's dedicated branch
    unwrapped — otherwise a LaTeX paper on a host with no engine would record
    `compile_failed: …` and lose the distinction between "could not compile"
    and "had nothing to compile with".
    """
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})

    result = service.fetch_source(_PAPER_KEY)

    assert result["eq_index_status"] == "latex_unavailable"
    assert not result["eq_index_status"].startswith("compile_failed")


def test_a_scan_verified_paper_indexes_with_latex_disabled(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The point of the whole change: the engine is acquired only where a
    compile probe is actually taken, so a paper the scan verifies needs no
    LaTeX capability at all."""
    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    _stage_fixture(project_root, "plain-literal")

    result = _resolve_scan(service, file_line="main.tex:8")

    assert [record["number"] for record in result["records"]] == ["1.1"]
    assert result["index_method"] == "source_scan"
    assert result["verified"] is True


# --- An internal defect is not a TeX diagnosis --------------------------------
#
# The prewarm must never break a fetch, so its catch stays broad. But a Python
# fault stringified under the `compile_failed:` prefix masquerades as a TeX
# problem — a reader went hunting for one that did not exist, and nothing
# reached the log with an `exception_type` to diagnose it from.


def test_an_internal_exception_records_internal_error_and_logs_it(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.logging import read_log_records

    service = _service(project_root, latex_enabled=True)
    literature = _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    monkeypatch.setattr(literature, "_latex_argv", lambda: ["/usr/bin/pdflatex"])

    async def _defect(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ValueError("too many values to unpack (expected 2)")

    monkeypatch.setattr(
        "openphysics.capabilities.literature.latex.resolve_equation", _defect
    )

    result = service.fetch_source(_PAPER_KEY)

    status = result["eq_index_status"]
    assert status == "internal_error"
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == status
    # The Python message never reaches the row.
    assert "unpack" not in status

    records = read_log_records(service.paths)
    logged = [r for r in records if r.get("event") == "eq_index_internal_error"]
    assert len(logged) == 1
    context = logged[0]["context"]
    assert context["exception_type"] == "ValueError"
    assert context["paper_key"] == _PAPER_KEY
    assert "unpack" in context["detail"]


def test_a_domain_refusal_still_records_a_compile_failure(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The distinction is the exception hierarchy, not the message: an
    OpenPhysicsError is a refusal the caller can act on and keeps its cause."""
    service = _service(project_root, latex_enabled=True)
    literature = _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    monkeypatch.setattr(literature, "_latex_argv", lambda: ["/usr/bin/pdflatex"])

    async def _refuse(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise NotFoundError("No catalog entry for 'X'")

    monkeypatch.setattr(
        "openphysics.capabilities.literature.latex.resolve_equation", _refuse
    )

    result = service.fetch_source(_PAPER_KEY)
    assert result["eq_index_status"] == "compile_failed:No catalog entry for 'X'"


def test_internal_error_renders_as_not_a_tex_problem() -> None:
    from openphysics.formatting import format_lit_get_paper_metadata

    text = format_lit_get_paper_metadata(
        {"paper_key": "A:2024", "tier": 2, "title": "T",
         "eq_index_status": "internal_error"}
    )
    assert (
        "Equation index: the last build failed on an internal error "
        "(not a TeX problem with this paper)." in text
    )


def test_resolve_equation_spells_out_a_recorded_internal_error() -> None:
    from openphysics.capabilities.literature.latex import _recorded_status_clause

    clause = _recorded_status_clause("internal_error")
    assert "internal error during indexing — not a TeX problem" in clause
    # Not quoted as one more verdict about the paper.
    assert "'internal_error'" not in clause


# --- one closing advice, one insertion seam -----------------------------------


def test_a_recorded_status_over_a_dual_failure_prints_the_advice_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reproduction from the papercut: a paper carrying a recorded status
    that fails again, on a message already closing with the extract advice.

    The recorded-status clause used to be appended and a second copy of the
    advice appended after it, wedging the parenthetical between the two copies.
    It now goes in at the same seam the probe cause does — ahead of the advice
    the message already carries."""
    from openphysics.capabilities.literature import latex as latex_module

    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "latex_unavailable"

    # What `_fallback_refusal` builds for a scan refusal whose compile probe also
    # failed: two diagnoses ahead of one closing advice.
    dual = latex_module._with_probe_cause(
        f"Equation indexing for {_PAPER_KEY} could not be verified: the source "
        "scan predicted 12 numbered equations but the PDF prints a different "
        "sequence. No equation map was cached. "
        + latex_module.EXTRACT_PDF_ADVICE,
        "it predicted 1 numbered equations",
    )

    def _raise_dual(**kwargs):  # type: ignore[no-untyped-def]
        raise LatexError(dual)

    monkeypatch.setattr(latex_module, "_load_or_build", _raise_dual)

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert message.count("lit.extract_pdf_text") == 1
    assert message.endswith(latex_module.EXTRACT_PDF_ADVICE)
    # Both diagnoses, and the recorded status, sit ahead of that one advice.
    assert "A compile-probe attempt also failed to verify:" in message
    assert "latex_unavailable" in message
    body = message[: -len(latex_module.EXTRACT_PDF_ADVICE)]
    assert "was last recorded as 'latex_unavailable'" in body


def test_a_recorded_status_on_a_single_sentence_failure_still_names_the_fallback(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message with no closing advice of its own gets the standing one."""
    from openphysics.capabilities.literature import latex as latex_module

    service = _service(project_root, latex_enabled=False)
    _wire(service, monkeypatch, {"main.tex": _MINIMAL_TEX})
    service.fetch_source(_PAPER_KEY)

    def _raise_bare(**kwargs):  # type: ignore[no-untyped-def]
        raise LatexError("LaTeX returned non-zero on 'main.tex'.")

    monkeypatch.setattr(latex_module, "_load_or_build", _raise_bare)

    with pytest.raises(LatexError) as excinfo:
        _resolve_directly(service, label="eq:1")

    message = str(excinfo.value)
    assert message == (
        "LaTeX returned non-zero on 'main.tex' (equation indexing for this paper "
        "was last recorded as 'latex_unavailable'). "
        + latex_module.EXTRACT_PDF_ADVICE
    )
