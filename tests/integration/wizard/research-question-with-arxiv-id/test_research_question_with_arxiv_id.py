"""GUI #13 (permanent hook): the daemon deterministically registers papers
referenced in the wizard research question, before the commit endpoint returns.

Committing Step 2 with an arXiv URL in ``research_question`` and literature
enabled parses the identifier and calls ``service.register_papers`` directly
(no Scout dispatch), so the ``papers`` row exists when the commit returns and
the catalog read surface (``list_papers``) shows it. Literature disabled → no
attempt. The literature network resolver is stubbed so the test is offline.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.daemon import create_app
from openphysics.project import ProjectPaths
from openphysics.service import BackendService

_ARXIV_ID = "2512.21255"
_STEP1 = {"provider": "claude_code", "assistant_orchestrator": "joint"}


def _step2(*, literature: bool) -> dict:
    return {
        "research_question": (
            f"Reproduce the calculations in https://arxiv.org/abs/{_ARXIV_ID}"
        ),
        "conventions": ["hbar=c=1"],
        "capabilities": {"latex": True, "literature": literature},
        "make_plan_if_none_present": True,
        "knowledge_source_strictness": "graph-or-papers",
        "max_rounds": 4,
        "verdict_threshold": "WARNING",
    }


@pytest.fixture
def stub_resolver(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the network resolver with an offline stub; record calls."""
    calls: list[str] = []

    async def _resolve(self: LiteratureCapability, identifier: str) -> Paper:
        calls.append(identifier)
        return Paper(
            identifiers=Identifiers(arxiv_id=_ARXIV_ID),
            folder="",
            title="Stub paper",
            authors=["A. Author"],
            abstract="",
            publication_year=2025,
            bibtex="",
            relevance=None,
            tier=1,
            tags=[],
        )

    monkeypatch.setattr(LiteratureCapability, "_resolve_with_fallback", _resolve)
    return calls


def _arxiv_rows(project_root: Path) -> list[str]:
    db_path = ProjectPaths(project_root).db_path
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [
            row["arxiv_id"]
            for row in conn.execute("SELECT arxiv_id FROM papers").fetchall()
        ]


def test_commit_registers_arxiv_paper_before_returning(
    project_root: Path, stub_resolver: list[str]
) -> None:
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=_STEP1).json().get(
        "initialized"
    ) is True

    response = client.post(
        "/project/wizard-step2/commit", json=_step2(literature=True)
    )
    assert response.status_code == 200
    assert response.json().get("ok") is True

    # The hook fired: the identifier was extracted from the research question and
    # the paper row is present the moment the commit returns.
    assert stub_resolver == [_ARXIV_ID]
    assert _ARXIV_ID in _arxiv_rows(project_root)

    # The catalog read surface (what workflow.get_status / the dashboard read)
    # now shows the paper.
    service = BackendService(project_root)
    listed = service.list_papers()
    assert any(
        _ARXIV_ID in str(paper) for paper in listed.get("papers", listed)
    )


def test_commit_with_literature_disabled_registers_nothing(
    project_root: Path, stub_resolver: list[str]
) -> None:
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=_STEP1).json().get(
        "initialized"
    ) is True

    response = client.post(
        "/project/wizard-step2/commit", json=_step2(literature=False)
    )
    assert response.status_code == 200
    assert response.json().get("ok") is True

    # Gated off: no extraction/registration attempt, no papers row.
    assert stub_resolver == []
    assert _arxiv_rows(project_root) == []


def _relevance_of(project_root: Path, arxiv_id: str) -> str | None:
    db_path = ProjectPaths(project_root).db_path
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT relevance FROM papers WHERE arxiv_id = ?", (arxiv_id,)
        ).fetchone()
        return None if row is None else row[0]


def test_resync_preserves_curated_relevance(
    project_root: Path, stub_resolver: list[str]
) -> None:
    """A PROJECT.md re-sync re-extracts every identifier still present, so the
    generic auto note lands only on first registration or over an empty note —
    a curated note survives every re-run."""
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=_STEP1).json().get(
        "initialized"
    ) is True
    assert client.post(
        "/project/wizard-step2/commit", json=_step2(literature=True)
    ).status_code == 200

    # First registration carries the generic auto note.
    generic = _relevance_of(project_root, _ARXIV_ID)
    assert generic and "research question" in generic

    # A human curates the note; a re-run of the hook (what import-project-md
    # does on any PROJECT.md diff) must not touch it.
    service = BackendService(project_root)
    service.update_paper(_ARXIV_ID, relevance="Key reference for the Ward identity check.")
    resolved_before = len(stub_resolver)
    service._auto_register_papers_from_project_text(
        _step2(literature=True)["research_question"], ["hbar=c=1"]
    )
    assert len(stub_resolver) == resolved_before + 1  # the hook genuinely ran
    assert _relevance_of(project_root, _ARXIV_ID) == (
        "Key reference for the Ward identity check."
    )

    # An empty stored note is fair game: the next re-sync backfills it.
    with sqlite3.connect(ProjectPaths(project_root).db_path) as conn:
        conn.execute(
            "UPDATE papers SET relevance = '' WHERE arxiv_id = ?", (_ARXIV_ID,)
        )
        conn.commit()
    service._auto_register_papers_from_project_text(
        _step2(literature=True)["research_question"], ["hbar=c=1"]
    )
    backfilled = _relevance_of(project_root, _ARXIV_ID)
    assert backfilled and "research question" in backfilled
