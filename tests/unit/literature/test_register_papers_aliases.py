"""``register_papers`` entry aliasing: one entry registers ONE paper.

An entry's ``identifiers`` list holds aliases of a single paper (INSPIRE
texkey, arXiv id, …), tried in order until one resolves. The historical
flatten registered the paper once per alias — "Registered 8 paper(s)" for
four papers, every texkey listed twice, and tier-2 sources fetched twice.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.errors import ValidationError
from openphysics.store import ensure_project


def _capability(project_root: Path) -> LiteratureCapability:
    store = ensure_project(project_root)
    return LiteratureCapability(store.paths, store, config=LiteratureConfig(enabled=True))


def _paper(texkey: str, arxiv_id: str) -> Paper:
    ids = Identifiers(inspire_texkey=texkey, arxiv_id=arxiv_id)
    return Paper(
        identifiers=ids,
        folder=ids.folder_base(),
        title="An alias paper",
        authors=["Alice"],
    )


@pytest.mark.asyncio
async def test_two_aliases_register_once(project_root: Path, monkeypatch) -> None:
    cap = _capability(project_root)
    calls: list[str] = []

    async def fake_resolve(identifier: str) -> Paper:
        calls.append(identifier)
        return _paper("Smith:2026abc", "2601.00001")

    monkeypatch.setattr(cap, "_resolve_with_fallback", fake_resolve)
    result = await cap.register_papers(
        [{"identifiers": ["Smith:2026abc", "2601.00001"], "relevance": "core"}]
    )
    assert result["count"] == 1
    assert result["error_count"] == 0
    assert len(result["registered"]) == 1
    assert result["registered"][0]["identifier"] == "Smith:2026abc"
    # the second alias is never resolved — the first success wins
    assert calls == ["Smith:2026abc"]
    listing = await cap.list_papers()
    assert len(listing["papers"]) == 1


@pytest.mark.asyncio
async def test_failed_alias_falls_through_to_the_next(project_root: Path, monkeypatch) -> None:
    cap = _capability(project_root)

    async def fake_resolve(identifier: str) -> Paper:
        if identifier == "Smith:2026abc":
            raise ValidationError("no INSPIRE record")
        return _paper("Smith:2026abc", "2601.00001")

    monkeypatch.setattr(cap, "_resolve_with_fallback", fake_resolve)
    result = await cap.register_papers(
        [{"identifiers": ["Smith:2026abc", "2601.00001"], "relevance": "core"}]
    )
    assert result["count"] == 1
    assert result["error_count"] == 0
    assert result["registered"][0]["identifier"] == "2601.00001"


@pytest.mark.asyncio
async def test_all_aliases_failing_yields_one_error_row(project_root: Path, monkeypatch) -> None:
    cap = _capability(project_root)

    async def fake_resolve(identifier: str) -> Paper:
        raise ValidationError(f"unresolvable {identifier}")

    monkeypatch.setattr(cap, "_resolve_with_fallback", fake_resolve)
    result = await cap.register_papers(
        [{"identifiers": ["A:1", "B:2"], "relevance": "core"}]
    )
    assert result["count"] == 0
    assert result["error_count"] == 1
    row = result["errors"][0]
    assert row["paper_index"] == 0
    assert "A:1" in row["identifier"] and "B:2" in row["identifier"]
    assert "unresolvable A:1" in row["error"] and "unresolvable B:2" in row["error"]


@pytest.mark.asyncio
async def test_distinct_entries_still_register_separately(project_root: Path, monkeypatch) -> None:
    cap = _capability(project_root)

    async def fake_resolve(identifier: str) -> Paper:
        n = identifier.split(":")[1]
        return _paper(f"Key:{n}", f"2601.0000{n}")

    monkeypatch.setattr(cap, "_resolve_with_fallback", fake_resolve)
    result = await cap.register_papers(
        [
            {"identifiers": ["X:1"], "relevance": "core"},
            {"identifiers": ["X:2"], "relevance": "background"},
        ]
    )
    assert result["count"] == 2
    assert [row["paper_index"] for row in result["registered"]] == [0, 1]
