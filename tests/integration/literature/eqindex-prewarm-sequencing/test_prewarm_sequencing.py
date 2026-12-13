r"""Where the eqmap prewarm runs, across every fetch entry point.

The index is verified against the paper's own PDF, and the source leg of a
both-artifact fetch runs first — so a prewarm left inside the source leg would
gate on an artifact that had not arrived yet, and every plain-TeX paper would
land as `index_unverified:pdf_missing` in the very call that downloaded its PDF.

Four call sites, four different answers:

1. `fetch_both` — the source leg defers, one prewarm after both settle.
2. `register_papers(tier=2)` — the same both-artifact pattern, the same lift.
3. `fetch_source` — nothing to defer to, so the prewarm stays where it was.
4. `fetch_pdf` — net-new: a row left `index_unverified:` gets its verdict
   re-derived, because the artifact it was waiting for just arrived.

Two properties are asserted at every lifted site: the response still carries
`eqmap_prewarmed`/`eq_index_status` under the same keys, and exactly ONE prewarm
runs per call — the site-4 re-trigger must not double-build inside a both-fetch.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.service import BackendService


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"
_PAPER_KEY = "Fixture:2026bbb"
_FOLDER = "Fixture_2026bbb"


class _FakeInspire:
    async def __aenter__(self) -> "_FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        ids = Identifiers(inspire_texkey=_PAPER_KEY, arxiv_id="2601.00003")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="A fixture paper",
            authors=["Alice"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FixtureArxiv:
    def __init__(self, fixture: str) -> None:
        self._fixture = FIXTURES / fixture

    async def __aenter__(self) -> "_FixtureArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        if source.exists():
            return source
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self._fixture / "source", source)
        return source

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "paper.pdf"
        shutil.copy(self._fixture / "paper.pdf", out)
        return out


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"enabled": True},
            "latex": {"enabled": False},
            "mathematica": {"enabled": False},
        },
    )
    return service


def _wire(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, fixture: str = "plain-literal"
):
    """A wired service plus a list recording every prewarm the call makes."""
    service = _service(project_root)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: _FixtureArxiv(fixture))

    prewarms: list[str] = []
    original = literature._prewarm_eqmap_cache

    async def _counted(paper_key: str, *, main_tex: str | None):
        prewarms.append(paper_key)
        return await original(paper_key, main_tex=main_tex)

    monkeypatch.setattr(literature, "_prewarm_eqmap_cache", _counted)
    return service, literature, prewarms


# --- site 1: fetch_both ----------------------------------------------------------


def test_fetch_both_prewarms_once_after_both_legs(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, prewarms = _wire(project_root, monkeypatch)

    result = service.fetch_both(_PAPER_KEY)

    assert prewarms == [_PAPER_KEY], "exactly one prewarm per call"
    # The PDF was on disk when the index was built, so the scan verified.
    assert result["eq_index_status"] == "ready"
    assert result["eqmap_prewarmed"] is True


def test_fetch_both_keeps_the_response_keys_across_the_lift(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The established response contract: the source leg's two keys are present
    at every entry point, whether the prewarm ran inside it or after it."""
    service, _, _ = _wire(project_root, monkeypatch)

    result = service.fetch_both(_PAPER_KEY)

    assert "eqmap_prewarmed" in result
    assert "eq_index_status" in result
    assert result["source_dir"] == f"literature/{_FOLDER}/source"
    assert result["pdf_path"] == f"literature/{_FOLDER}/paper.pdf"
    # The row snapshot in the response is the one carrying this call's verdict,
    # not the PDF leg's earlier one.
    assert result["paper"]["eq_index_status"] == "ready"


# --- site 2: register_papers(tier=2) -----------------------------------------------


def test_register_tier2_prewarms_once_after_both_legs(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, prewarms = _wire(project_root, monkeypatch)

    result = service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "seed.", "tier": 2}]
    )

    assert prewarms == [_PAPER_KEY]
    entry = result["registered"][0]
    assert entry["status"] == "downloaded_both"
    assert entry["paper"]["eq_index_status"] == "ready"
    assert entry["fetch_source"]["eqmap_prewarmed"] is True
    assert entry["fetch_source"]["eq_index_status"] == "ready"


# --- site 3: source-only fetch -------------------------------------------------------


def test_source_only_fetch_still_prewarms_inline(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to defer to, so the prewarm stays where it was. With no PDF the
    scan cannot be verified, and a plain-TeX paper has no probe tier — so the
    honest verdict is the remediable pending one."""
    service, _, prewarms = _wire(project_root, monkeypatch)

    result = service.fetch_source(_PAPER_KEY)

    assert prewarms == [_PAPER_KEY]
    assert result["eq_index_status"] == "index_unverified:pdf_missing"
    assert result["eqmap_prewarmed"] is False
    assert not (project_root / "literature" / _FOLDER / "paper.pdf").exists()


# --- site 4: the standalone PDF fetch re-triggers ---------------------------------------


def test_a_standalone_pdf_fetch_completes_a_pending_index(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The net-new logic. The row was pending on an artifact that has now
    arrived, so the verdict is re-derived rather than waiting for a re-fetch of
    the source the user has no reason to make."""
    service, _, prewarms = _wire(project_root, monkeypatch)
    service.fetch_source(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "index_unverified:pdf_missing"
    prewarms.clear()

    result = service.fetch_pdf(_PAPER_KEY)

    assert prewarms == [_PAPER_KEY], "exactly one re-triggered prewarm"
    assert result["eq_index_status"] == "ready"
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"


def test_a_standalone_pdf_fetch_leaves_a_settled_row_alone(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-trigger is scoped to the one status it can repair. A row already
    `ready` — or failed for a reason a PDF cannot fix — is not rebuilt."""
    service, _, prewarms = _wire(project_root, monkeypatch)
    service.fetch_both(_PAPER_KEY)
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"
    prewarms.clear()

    service.fetch_pdf(_PAPER_KEY)

    assert prewarms == []


def test_a_tier_one_pdf_fetch_is_a_no_op_for_the_index(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No `main_tex`, so there is nothing to index and nothing to re-derive."""
    service, _, prewarms = _wire(project_root, monkeypatch)
    service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "tier-1 row.", "tier": 1}]
    )
    prewarms.clear()

    service.fetch_pdf(_PAPER_KEY)

    assert prewarms == []
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] is None


# --- auto_promote --------------------------------------------------------------------


def test_auto_promote_makes_a_tier_one_plain_tex_paper_resolvable_in_one_call(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole point of the both-fetch change. Source-only promotion would
    strand this paper as `index_unverified:pdf_missing` inside the very call
    meant to make it resolvable."""
    service, literature, _ = _wire(project_root, monkeypatch)
    service.register_papers(
        [{"identifiers": [_PAPER_KEY], "relevance": "tier-1 row.", "tier": 1}]
    )

    result = asyncio.run(
        literature.resolve_equation(
            _PAPER_KEY, file_line="main.tex:8", auto_promote=True
        )
    )

    assert [r["number"] for r in result["records"]] == ["1.1"]
    assert service.get_paper(_PAPER_KEY)["tier"] == 2
    assert (project_root / "literature" / _FOLDER / "paper.pdf").is_file()
