r"""Cache v5: adapter metadata, the PDF in a scan map's digest, v4 invalidation.

A cached map has to answer two questions a cache *hit* is otherwise silent
about: which indexer built it, and whether that indexer verified it. Without
them a hit could not report the same `index_method`/`verified` the build did,
and the response would degrade the moment the cache warmed.

The freshness digest follows from the same idea. A compile-probe map is a claim
about the source; a scan-built map is a claim about the source *and* the PDF it
was checked against, so replacing the PDF invalidates it.
"""

from __future__ import annotations

import json
from pathlib import Path

from openphysics.capabilities.literature.latex import (
    CACHE_FILENAME,
    CACHE_VERSION,
    INDEX_METHOD_LATEX_PROBE,
    INDEX_METHOD_PLAIN_TEX_PROBE,
    INDEX_METHOD_SOURCE_SCAN,
    EqRecord,
    IndexMeta,
    _cache_fresh,
    _load_cache,
    _load_or_build,
    _save_cache,
    _source_digest,
)
from openphysics.capabilities.literature.plain_tex import SCANNER_VERSION
from openphysics.capabilities.literature.plain_tex_probe import PROBE_VERSION


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"
MAIN = "main.tex"


def _stage(tmp_path: Path, fixture: str) -> tuple[Path, Path, Path]:
    """Copy a fixture into a paper-folder layout: ``(folder, source, pdf)``."""
    import shutil

    folder = tmp_path / "paper"
    shutil.copytree(FIXTURES / fixture / "source", folder / "source")
    pdf = folder / "paper.pdf"
    fixture_pdf = FIXTURES / fixture / "paper.pdf"
    if fixture_pdf.is_file():
        shutil.copy(fixture_pdf, pdf)
    return folder, folder / "source", pdf


def _build(folder: Path, source: Path, pdf: Path):
    return _load_or_build(
        source_dir=source,
        main_tex=MAIN,
        cache_path=folder / CACHE_FILENAME,
        pdf_path=pdf,
        latex_argv=lambda: ["/nonexistent/pdflatex"],
        paper_key="Smith:2026abc",
    )


# --- what a build records --------------------------------------------------------


def test_a_scan_built_map_records_its_adapter_and_verification(
    tmp_path: Path,
) -> None:
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    records, cache_hit, built, meta = _build(folder, source, pdf)

    assert (cache_hit, built) == (False, True)
    assert (meta.adapter, meta.verified, meta.compiled) == (
        INDEX_METHOD_SOURCE_SCAN,
        True,
        False,
    )
    assert meta.scanner_version == SCANNER_VERSION
    assert meta.pdf_tag_count == len(records)

    data = json.loads((folder / CACHE_FILENAME).read_text(encoding="utf-8"))
    assert data["version"] == CACHE_VERSION
    assert data["metadata"]["adapter"] == INDEX_METHOD_SOURCE_SCAN
    assert data["metadata"]["verified"] is True
    assert data["metadata"]["verified_against"] == "pdf_sequence"


def test_a_cache_hit_reports_the_provenance_the_build_recorded(
    tmp_path: Path,
) -> None:
    """The plumbing that makes the response fields survive a warm cache."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    _build(folder, source, pdf)

    records, cache_hit, built, meta = _build(folder, source, pdf)

    assert (cache_hit, built) == (True, False)
    assert (meta.adapter, meta.verified) == (INDEX_METHOD_SOURCE_SCAN, True)
    assert records


def test_a_probe_built_map_reports_verified_false() -> None:
    """A compiled map was not PDF-checked; the field says so rather than
    borrowing the scan's confidence."""
    meta = IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=True)
    assert meta.to_dict()["verified"] is False
    assert meta.to_dict()["verified_against"] is None


# --- freshness -------------------------------------------------------------------


def test_a_scan_maps_digest_covers_the_pdf(tmp_path: Path) -> None:
    """The map claims the source scan agrees with *that* PDF, so a different
    PDF is a different claim and must be re-verified."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    _build(folder, source, pdf)
    assert _cache_fresh(source, folder / CACHE_FILENAME, MAIN, pdf) is True

    pdf.write_bytes(pdf.read_bytes() + b"\n% appended\n")
    assert _cache_fresh(source, folder / CACHE_FILENAME, MAIN, pdf) is False


def test_a_probe_maps_digest_does_not_cover_the_pdf(tmp_path: Path) -> None:
    """A compile-probe map never consulted the PDF, so replacing it changes
    nothing about whether the map is still right."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    _save_cache(
        cache_path,
        [EqRecord(number="1", file=MAIN, line=1)],
        source_hash=_source_digest(source, MAIN),
        meta=IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=True),
    )
    assert _cache_fresh(source, cache_path, MAIN, pdf) is True

    pdf.write_bytes(pdf.read_bytes() + b"\n% appended\n")
    assert _cache_fresh(source, cache_path, MAIN, pdf) is True


def test_editing_the_source_invalidates_a_scan_map(tmp_path: Path) -> None:
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    _build(folder, source, pdf)
    (source / MAIN).write_text("% replaced\n", encoding="utf-8")
    assert _cache_fresh(source, folder / CACHE_FILENAME, MAIN, pdf) is False


def test_a_v4_cache_is_invalid(tmp_path: Path) -> None:
    """Every v4 cache predates the scan adapter, so its provenance cannot be
    stated; it rebuilds once rather than being served with a guessed identity."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    cache_path.write_text(
        json.dumps(
            {
                "version": 4,
                "source_hash": _source_digest(source, MAIN),
                "records": [{"number": "1.1", "file": MAIN, "line": 8}],
            }
        ),
        encoding="utf-8",
    )
    assert _cache_fresh(source, cache_path, MAIN, pdf) is False


def test_a_scanner_version_bump_invalidates_a_scan_map(tmp_path: Path) -> None:
    """A grammar change can alter a prediction, so maps built by an older
    scanner are rebuilt and re-verified rather than served."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    _save_cache(
        cache_path,
        [EqRecord(number="1.1", file=MAIN, line=8)],
        source_hash=_source_digest(source, MAIN, pdf_path=pdf),
        meta=IndexMeta(
            adapter=INDEX_METHOD_SOURCE_SCAN,
            verified=True,
            scanner_version=SCANNER_VERSION - 1,
        ),
    )
    assert _cache_fresh(source, cache_path, MAIN, pdf) is False


def test_a_probe_version_bump_invalidates_a_plain_tex_probe_map(
    tmp_path: Path,
) -> None:
    """A wrapper change can alter what the probe captures, for the same reason a
    grammar change can alter what the scanner predicts."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    _save_cache(
        cache_path,
        [EqRecord(number="1.1", file=MAIN, line=8)],
        source_hash=_source_digest(source, MAIN, pdf_path=pdf),
        meta=IndexMeta(
            adapter=INDEX_METHOD_PLAIN_TEX_PROBE,
            verified=True,
            probe_version=PROBE_VERSION - 1,
        ),
    )
    assert _cache_fresh(source, cache_path, MAIN, pdf) is False


def test_a_probe_built_map_is_a_claim_about_the_pdf_too(tmp_path: Path) -> None:
    """It was gate-verified against that PDF before it was cached, exactly as a
    scan-built map was, so a replaced PDF invalidates it."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    meta = IndexMeta(
        adapter=INDEX_METHOD_PLAIN_TEX_PROBE,
        verified=True,
        probe_version=PROBE_VERSION,
    )
    _save_cache(
        cache_path,
        [EqRecord(number="1.1", file=MAIN, line=8)],
        source_hash=_source_digest(source, MAIN, pdf_path=pdf),
        meta=meta,
    )
    assert _cache_fresh(source, cache_path, MAIN, pdf) is True
    pdf.write_bytes(pdf.read_bytes() + b"\n% different\n")
    assert _cache_fresh(source, cache_path, MAIN, pdf) is False


def test_a_cache_with_no_metadata_reads_as_a_probe_map(tmp_path: Path) -> None:
    """Total rather than raising on a hand-edited file: a map with no stated
    adapter is a compile-probe map, which is what every map was before the scan
    existed."""
    folder, source, pdf = _stage(tmp_path, "plain-literal")
    cache_path = folder / CACHE_FILENAME
    cache_path.write_text(
        json.dumps(
            {
                "version": CACHE_VERSION,
                "source_hash": _source_digest(source, MAIN),
                "records": [{"number": "1.1", "file": MAIN, "line": 8}],
            }
        ),
        encoding="utf-8",
    )
    records, meta = _load_cache(cache_path)
    assert (meta.adapter, meta.verified) == (INDEX_METHOD_LATEX_PROBE, False)
    assert len(records) == 1
