"""Validation rules for ``register_papers`` entry shape.

Exercises :py:meth:`LiteratureCapability._normalize_register_entry` directly
so the entry-shape contract is locked without requiring network or a fully
configured capability instance.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.errors import ValidationError


_normalize = LiteratureCapability._normalize_register_entry


def test_minimal_entry_defaults_tier_to_1_and_carries_no_tags() -> None:
    ids, relevance, tier, tags = _normalize(
        {"identifiers": ["Smith:2026abc"], "relevance": "background"}, 0
    )
    assert ids == ["Smith:2026abc"]
    assert relevance == "background"
    assert tier == 1
    assert tags == []


def test_explicit_tier_2_kept() -> None:
    _, _, tier, _ = _normalize(
        {"identifiers": ["A"], "relevance": "r", "tier": 2}, 0
    )
    assert tier == 2


def test_strips_whitespace_on_identifiers_relevance_and_tags() -> None:
    ids, relevance, _, tags = _normalize(
        {
            "identifiers": ["  Smith:2026abc  "],
            "relevance": "  background  ",
            "tags": ["  hep-th  "],
        },
        0,
    )
    assert ids == ["Smith:2026abc"]
    assert relevance == "background"
    assert tags == ["hep-th"]


def test_rejects_non_mapping_entry() -> None:
    with pytest.raises(ValidationError, match=r"papers\[0\] must be an object"):
        _normalize("nope", 0)  # type: ignore[arg-type]


def test_rejects_missing_or_empty_identifiers() -> None:
    with pytest.raises(ValidationError, match="identifiers"):
        _normalize({"relevance": "r"}, 0)
    with pytest.raises(ValidationError, match="identifiers"):
        _normalize({"identifiers": [], "relevance": "r"}, 0)
    with pytest.raises(ValidationError, match="identifiers"):
        _normalize({"identifiers": [""], "relevance": "r"}, 0)
    with pytest.raises(ValidationError, match="identifiers"):
        _normalize({"identifiers": "not-a-list", "relevance": "r"}, 0)


def test_rejects_missing_or_empty_relevance() -> None:
    with pytest.raises(ValidationError, match="relevance"):
        _normalize({"identifiers": ["A"]}, 0)
    with pytest.raises(ValidationError, match="relevance"):
        _normalize({"identifiers": ["A"], "relevance": "   "}, 0)


def test_rejects_invalid_tier() -> None:
    with pytest.raises(ValidationError, match="tier"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tier": 0}, 0)
    with pytest.raises(ValidationError, match="tier"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tier": 3}, 0)


def test_entry_index_in_error_message() -> None:
    with pytest.raises(ValidationError, match=r"papers\[2\]"):
        _normalize({"identifiers": ["A"]}, 2)  # missing relevance


def test_rejects_off_shape_tags() -> None:
    with pytest.raises(ValidationError, match="tags"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tags": "hep-th"}, 0)
    with pytest.raises(ValidationError, match="tags"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tags": [5]}, 0)
    with pytest.raises(ValidationError, match="tags"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tags": ["  "]}, 0)


def test_rejects_bool_tier_even_though_True_equals_1() -> None:
    # ``True == 1`` in Python; the helper must still reject bool to keep the
    # contract honest.
    with pytest.raises(ValidationError, match="tier"):
        _normalize({"identifiers": ["A"], "relevance": "r", "tier": True}, 0)


# ---------------------------------------------------------------------------
# Multi-entry mixed-tier batching — the load-bearing case this rewrite enables.
# ---------------------------------------------------------------------------


class _FakeCatalog:
    """Minimal stand-in for ``LiteratureCatalog.upsert_metadata``."""

    def __init__(self) -> None:
        self.upserts: list[tuple[str, str]] = []
        self.last_paper: Any = None
        self.rows: dict[str, Any] = {}

    async def upsert_metadata(
        self, paper: Any, *, relevance_only_if_new: bool = False
    ) -> Any:
        self.upserts.append((paper.identifier, paper.relevance))
        self.last_paper = paper
        self.rows[paper.paper_key] = paper
        return paper  # carries .paper_key, .to_dict(), unchanged

    async def find(self, identifier: Any) -> Any:
        """``register_papers`` re-reads the row after the inline fetch, so the
        response reflects the tier/main_tex/eq-index state the fetch left."""
        return self.rows.get(str(identifier))


class _FakePaper:
    """Tiny stub with the attributes ``register_papers`` reads on the
    resolved/stored paper: ``paper_key``, ``relevance`` (set by caller),
    ``to_dict()``, plus a synthetic ``identifier`` for assertion."""

    def __init__(self, identifier: str) -> None:
        self.identifier = identifier
        self.paper_key = identifier
        self.relevance = ""

    def to_dict(self) -> dict:
        return {"paper_key": self.paper_key, "relevance": self.relevance}


def _make_fake_capability(
    *, source_error: Exception | None = None, pdf_error: Exception | None = None
) -> SimpleNamespace:
    """Build a ``self`` stub carrying just the attributes ``register_papers``
    needs. Each fetch records a call so we can assert per-tier dispatch; the
    optional errors make one artifact's fetch fail while the other still runs."""
    fake = SimpleNamespace()
    fake.catalog = _FakeCatalog()
    # register_papers reads the registration build-policy default fresh from
    # project config; an empty config yields the 'buildable' default.
    fake.paths = SimpleNamespace(load_config=lambda: {})
    fake.fetch_source_calls: list[str] = []
    fake.fetch_pdf_calls: list[str] = []

    def _require_enabled() -> None:
        return None

    async def _resolve_with_fallback(identifier: str) -> _FakePaper:
        return _FakePaper(identifier)

    # The tier-2 branch downloads against the row its own resolve just landed,
    # so the seam it drives is the per-artifact fetch, not the public
    # resolve-then-fetch entry point.
    async def _fetch_source_for(
        stored: _FakePaper, paper_key: str, *, defer_prewarm: bool = False
    ) -> dict:
        fake.fetch_source_calls.append(paper_key)
        if source_error is not None:
            raise source_error
        return {"status": "ok", "paper_key": paper_key}

    async def _fetch_pdf_for(stored: _FakePaper, paper_key: str) -> dict:
        fake.fetch_pdf_calls.append(paper_key)
        if pdf_error is not None:
            raise pdf_error
        return {"status": "ok", "paper_key": paper_key}

    # The tier-2 branch defers the source leg's prewarm and runs it once both
    # artifacts have settled, so the index can be verified against the PDF this
    # call downloaded. The stub records that it fired, exactly once.
    async def _prewarm_after_both(paper_key: str, source_result: dict | None) -> None:
        fake.prewarm_calls.append(paper_key)

    fake.prewarm_calls: list[str] = []
    fake._require_enabled = _require_enabled
    fake._resolve_with_fallback = _resolve_with_fallback
    fake._fetch_source_for = _fetch_source_for
    fake._fetch_pdf_for = _fetch_pdf_for
    fake._prewarm_after_both = _prewarm_after_both
    fake._attempt_both = LiteratureCapability._attempt_both
    # The static validation helper is reached via ``self._normalize_register_entry``
    # in register_papers, so it must be present on the stub.
    fake._normalize_register_entry = LiteratureCapability._normalize_register_entry
    return fake


def _run(coro):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coro)


def test_multi_entry_mixed_tier_routes_each_paper_correctly() -> None:
    """One ``register_papers`` call with two entries — one tier-1, one
    tier-2 — registers both, applies each entry's own relevance, and
    fetches only for the tier-2 entry."""
    fake = _make_fake_capability()
    papers = [
        {"identifiers": ["A"], "relevance": "first paper"},                # tier 1 (default)
        {"identifiers": ["B"], "relevance": "second paper", "tier": 2},
    ]
    result = _run(LiteratureCapability.register_papers(fake, papers))

    assert result["count"] == 2
    assert result["error_count"] == 0
    # Per-paper relevance was applied — not collapsed to one shared value.
    assert fake.catalog.upserts == [
        ("A", "first paper"),
        ("B", "second paper"),
    ]
    # Only the tier-2 entry triggers fetches, and it fetches both artifacts.
    assert fake.fetch_source_calls == ["B"]
    assert fake.fetch_pdf_calls == ["B"]
    # Result rows carry paper_index attribution.
    assert [r["paper_index"] for r in result["registered"]] == [0, 1]
    assert [r["status"] for r in result["registered"]] == [
        "registered",
        "downloaded_both",
    ]
    assert result["fetch_failures"] == []


def test_tier2_source_failure_still_fetches_the_pdf() -> None:
    """The two artifacts are fetched independently: a failed source fetch does
    not cancel the PDF, and the entry reports the PDF it did get plus a warning
    naming what it did not."""
    fake = _make_fake_capability(source_error=RuntimeError("no arXiv source"))
    result = _run(
        LiteratureCapability.register_papers(
            fake, [{"identifiers": ["B"], "relevance": "r", "tier": 2}]
        )
    )

    assert fake.fetch_source_calls == ["B"]
    assert fake.fetch_pdf_calls == ["B"]
    entry = result["registered"][0]
    assert entry["status"] == "downloaded_pdf"
    assert "fetch_pdf" in entry and "fetch_source" not in entry
    assert entry["fetch_warning"] == "source fetch failed: no arXiv source"
    assert "fetch_error" not in entry
    failure = result["fetch_failures"][0]
    assert failure["stage"] == "source"
    assert failure["source_error"] == "no arXiv source"
    assert "pdf_error" not in failure


def test_tier2_pdf_failure_keeps_the_source_fetch() -> None:
    """The mirror direction: the source landed, only the PDF is missing."""
    fake = _make_fake_capability(pdf_error=RuntimeError("pdf 404"))
    result = _run(
        LiteratureCapability.register_papers(
            fake, [{"identifiers": ["B"], "relevance": "r", "tier": 2}]
        )
    )

    entry = result["registered"][0]
    assert entry["status"] == "downloaded_source"
    assert "fetch_source" in entry and "fetch_pdf" not in entry
    assert entry["fetch_warning"] == "pdf fetch failed: pdf 404"
    failure = result["fetch_failures"][0]
    assert failure["stage"] == "pdf"
    assert failure["pdf_error"] == "pdf 404"
    assert "source_error" not in failure


def test_tier2_both_artifacts_failing_downloads_nothing() -> None:
    """Nothing downloaded: the row stays registered and both errors are named."""
    fake = _make_fake_capability(
        source_error=RuntimeError("no arXiv source"), pdf_error=RuntimeError("pdf 404")
    )
    result = _run(
        LiteratureCapability.register_papers(
            fake, [{"identifiers": ["B"], "relevance": "r", "tier": 2}]
        )
    )

    entry = result["registered"][0]
    assert entry["status"] == "registered"
    assert entry["fetch_error"] == "source: no arXiv source; pdf: pdf 404"
    assert "fetch_warning" not in entry
    failure = result["fetch_failures"][0]
    assert failure["stage"] == "source_and_pdf"
    assert failure["source_error"] == "no arXiv source"
    assert failure["pdf_error"] == "pdf 404"


def test_multi_identifier_single_entry_registers_one_paper() -> None:
    """An entry's identifiers are aliases of one paper (texkey + arXiv id):
    the first that resolves wins, the entry registers once, and tier 2
    fetches once."""
    fake = _make_fake_capability()
    papers = [
        {
            "identifiers": ["tex_key", "arxiv_key"],
            "relevance": "same paper, two keys",
            "tier": 2,
        }
    ]
    result = _run(LiteratureCapability.register_papers(fake, papers))

    assert result["count"] == 1
    assert fake.catalog.upserts == [("tex_key", "same paper, two keys")]
    assert fake.fetch_source_calls == ["tex_key"]
    assert [r["paper_index"] for r in result["registered"]] == [0]
    assert result["registered"][0]["identifier"] == "tex_key"


def test_duplicate_identifier_across_entries_rejected() -> None:
    """An identifier appearing in two entries would silently take the later
    entry's relevance/tier with no diagnostic — reject it up front."""
    fake = _make_fake_capability()
    papers = [
        {"identifiers": ["A"], "relevance": "first reason"},
        {"identifiers": ["A"], "relevance": "second reason", "tier": 2},
    ]
    with pytest.raises(ValidationError, match=r"duplicate identifier"):
        _run(LiteratureCapability.register_papers(fake, papers))


def test_registration_stamps_configured_default_build_policy() -> None:
    """The build-policy default is read fresh from project config at call time
    (the capability's own config is baked at construction) and stamped on each
    registered paper before upsert."""
    fake = _make_fake_capability()
    fake.paths = SimpleNamespace(
        load_config=lambda: {
            "capabilities": {"literature": {"default_build_policy": "do_not_build"}}
        }
    )
    result = _run(
        LiteratureCapability.register_papers(
            fake, [{"identifiers": ["A"], "relevance": "seed"}]
        )
    )
    assert [r["identifier"] for r in result["registered"]] == ["A"]
    assert fake.catalog.last_paper is not None
    assert fake.catalog.last_paper.build_policy == "do_not_build"


def test_entry_tags_reach_the_catalog_write_alongside_tier_and_relevance() -> None:
    """`tags` is applied to the paper the registration upserts, so the catalog
    entry carries them from registration — no second `update_paper` round-trip.
    Mixed with `tier` and `relevance` in one call, each entry keeping its own."""
    fake = _make_fake_capability()
    papers = [
        {"identifiers": ["A"], "relevance": "first", "tags": ["hep-th", "review"]},
        {"identifiers": ["B"], "relevance": "second", "tier": 2, "tags": ["susy"]},
        {"identifiers": ["C"], "relevance": "third"},
    ]
    result = _run(LiteratureCapability.register_papers(fake, papers))

    assert result["count"] == 3
    assert fake.catalog.rows["A"].tags == ["hep-th", "review"]
    assert fake.catalog.rows["B"].tags == ["susy"]
    assert fake.catalog.rows["C"].tags == []
    # `tier` still routes independently of `tags`: only the tier-2 entry fetches.
    assert fake.fetch_source_calls == ["B"]


def test_malformed_tags_refuse_the_whole_call_before_any_registration() -> None:
    """Entry shape is pre-flight: like a malformed `tier`, a malformed `tags`
    refuses the call before the first paper resolves. Per-paper isolation covers
    resolution and fetch failures, not shape errors."""
    fake = _make_fake_capability()
    papers = [
        {"identifiers": ["A"], "relevance": "fine"},
        {"identifiers": ["B"], "relevance": "bad tags", "tags": "hep-th"},
    ]
    with pytest.raises(ValidationError, match=r"papers\[1\].tags"):
        _run(LiteratureCapability.register_papers(fake, papers))
    assert fake.catalog.upserts == []
