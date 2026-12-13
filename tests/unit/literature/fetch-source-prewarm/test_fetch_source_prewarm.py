"""``fetch_source`` pre-warms the ``.eqmap.json`` cache.

`concerns-coverage-matrix.md` pins the contract: the ~2.6s cold
``pdflatex`` compile in ``resolve_equation`` is paid once, at
``fetch_source`` time, so subsequent equation-lookup calls hit the
cached eqmap.

The implementation is best-effort: if the LaTeX capability is
disabled, the engine is missing from PATH, or the compile fails,
``fetch_source`` still succeeds — the cache is an optimization, not
a correctness gate. The response surfaces ``eqmap_prewarmed: bool``
so callers (and this test) can confirm the prewarm path executed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.latex import LatexError
from openphysics.errors import ValidationError
from openphysics.service import BackendService


class _FakeInspire:
    async def __aenter__(self) -> "_FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        ids = Identifiers(inspire_texkey="Smith:2026abc", arxiv_id="2601.00001")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="A prewarm paper",
            authors=["Alice"],
            abstract="",
            publication_year=2026,
            bibtex="@article{Smith:2026abc,}\n",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FakeArxiv:
    def __init__(self, source_tex: str) -> None:
        self._source_tex = source_tex

    async def __aenter__(self) -> "_FakeArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "main.tex").write_text(self._source_tex, encoding="utf-8")
        return source

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        # A stub, not a real PDF: an unparseable one is treated exactly like an
        # absent one by the verification gate, which is the behaviour these
        # LaTeX fixtures rely on to keep reaching the compile probe.
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "paper.pdf"
        out.write_bytes(b"%PDF-1.4 stub\n")
        return out


def _enabled_service(project_root: Path, *, latex_enabled: bool) -> BackendService:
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


_MINIMAL_TEX = (
    "\\documentclass{article}\n"
    "\\begin{document}\n"
    "$E = mc^2$\n"
    "\\end{document}\n"
)


@pytest.mark.skipif(
    not Path("/usr/local/texlive").exists() and not Path("/usr/bin/pdflatex").is_file(),
    reason="S42 prewarm exercise requires a local pdflatex install",
)
def test_fetch_source_prewarms_eqmap_cache(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When LaTeX is enabled, ``fetch_source`` builds the eqmap cache
    eagerly. The cache file lives next to the paper folder; the
    response reports ``eqmap_prewarmed=True``."""
    service = _enabled_service(project_root, latex_enabled=True)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(
        literature, "_arxiv_client", lambda: _FakeArxiv(_MINIMAL_TEX)
    )

    result = service.fetch_source("Smith:2026abc")

    assert result["eqmap_prewarmed"] is True, (
        f"S42: fetch_source should prewarm the eqmap cache when LaTeX is "
        f"enabled; response was {result!r}"
    )
    cache_path = (
        project_root
        / "literature"
        / "Smith_2026abc"
        / ".eqmap.json"
    )
    assert cache_path.is_file(), (
        f"S42: expected the prewarmed cache at {cache_path}; "
        f"contents of literature/: {[p.name for p in (project_root / 'literature').iterdir()]}"
    )


def test_fetch_source_skips_prewarm_when_latex_disabled(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the LaTeX capability is disabled the prewarm is silently
    skipped — fetch_source must still succeed (download is the primary
    deliverable; the cache is an optimization)."""
    service = _enabled_service(project_root, latex_enabled=False)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(
        literature, "_arxiv_client", lambda: _FakeArxiv(_MINIMAL_TEX)
    )

    result = service.fetch_source("Smith:2026abc")

    assert result["eqmap_prewarmed"] is False
    assert result["paper"]["tier"] == 2  # download still landed


def test_prewarm_helper_swallows_arbitrary_failures(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prewarm helper must never propagate exceptions to
    ``fetch_source`` — the cache is best-effort. We simulate a hard
    failure inside the resolver and confirm prewarm reports the failure
    as a status without raising."""
    service = _enabled_service(project_root, latex_enabled=True)
    literature = service._literature()

    # Pin the engine-missing guard (path A) so it can never raise
    # ValidationError regardless of host PATH. This forces the resolver
    # swallow (path B) to be the only possible source of the False
    # result, so the assertion below is not satisfied vacuously on hosts
    # without pdflatex.
    monkeypatch.setattr(
        literature, "_latex_argv", lambda: ["/usr/bin/pdflatex"]
    )

    boom_calls: list[tuple[object, ...]] = []

    async def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        boom_calls.append(args)
        raise RuntimeError("simulated resolver failure")

    # ``_prewarm_eqmap_cache`` binds the resolver from
    # ``openphysics.capabilities.literature.latex`` at call time; patch it there.
    monkeypatch.setattr(
        "openphysics.capabilities.literature.latex.resolve_equation", _boom
    )

    status = asyncio.run(
        literature._prewarm_eqmap_cache("Smith:2026abc", main_tex="main.tex")
    )
    # A `RuntimeError` is not an `OpenPhysicsError`, so it is a defect in the
    # build rather than a refusal about the paper: the row says so, and the
    # message goes to the log instead of masquerading as a compile cause.
    assert status == "internal_error"
    assert boom_calls, (
        "prewarm must reach the resolver (path B) and swallow its "
        "RuntimeError; _boom was never invoked, so the failure status came "
        "from the engine-missing guard (path A), not the resolver swallow"
    )


def test_resolve_equation_auto_promote_fetches_both_artifacts(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resolve_equation(auto_promote=True)`` on a tier-1 row promotes it fully.

    Promotion fetches the source *and* the PDF. Source-only would strand the
    very papers the flag exists for: the index is verified against the paper's
    PDF, and the paper's format is not knowable until its source is on disk, so
    the call meant to make a paper resolvable cannot decide to skip the artifact
    the verification needs.
    """
    service = _enabled_service(project_root, latex_enabled=False)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: _FakeArxiv(_MINIMAL_TEX))
    service.register_papers(
        [{"identifiers": ["Smith:2026abc"], "relevance": "tier-1 row.", "tier": 1}]
    )

    fetched: list[str] = []
    original_fetch = literature.fetch_both

    async def _spy_fetch(identifier: str):  # type: ignore[no-untyped-def]
        fetched.append(identifier)
        return await original_fetch(identifier)

    monkeypatch.setattr(literature, "fetch_both", _spy_fetch)
    # LaTeX disabled and the fixture is a LaTeX paper whose scan cannot verify,
    # so the resolve step errors after promotion; we only assert the promotion.
    with pytest.raises(ValidationError):
        service.resolve_equation("Smith:2026abc", label="eq:1", auto_promote=True)

    assert fetched == ["Smith:2026abc"]
    assert literature_tier(service, "Smith:2026abc") == 2
    folder = project_root / "literature" / "Smith_2026abc"
    assert (folder / "source" / "main.tex").is_file()
    assert (folder / "paper.pdf").is_file()


def test_resolve_equation_default_does_not_promote(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``auto_promote``, a tier-1 row is left untouched and the
    tier-1 gate error surfaces (no silent fetch)."""
    service = _enabled_service(project_root, latex_enabled=False)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: _FakeArxiv(_MINIMAL_TEX))
    service.register_papers(
        [{"identifiers": ["Smith:2026abc"], "relevance": "tier-1 row.", "tier": 1}]
    )

    fetched: list[str] = []
    monkeypatch.setattr(
        literature, "fetch_both", lambda identifier: fetched.append(identifier)
    )

    # The tier-1 gate is the resolver's own refusal, reached before any engine
    # is asked for — the engine is acquired lazily and only where a compile
    # probe is actually taken.
    with pytest.raises(LatexError, match="tier 1"):
        service.resolve_equation("Smith:2026abc", label="eq:1")

    assert fetched == []
    assert literature_tier(service, "Smith:2026abc") == 1


def literature_tier(service: BackendService, paper_key: str) -> int:
    return service.get_paper(paper_key)["tier"]
