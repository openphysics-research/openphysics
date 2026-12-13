"""eqmap cache invalidation: cache version and source content hash.

The equation-number map under ``literature/<paper>/.eqmap.json`` is built from a
LaTeX compile of the paper's own source tree. The cache is invalidated on two
signals: the ``version`` field (a bump means the stored record semantics changed
— pre-v3 caches held wrong file/line data, so an old cache must rebuild) and the
``source_hash`` — a content digest of the tree's ``*.tex`` files plus the main
file compiled.

The digest replaced an mtime comparison (C65). A re-fetched e-print carries the
archive's own timestamps, which can be *older* than an existing cache, so mtime
would serve a stale eqmap for source that genuinely changed. Content answers the
question mtime only approximates.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from openphysics.capabilities.literature import latex as lit_latex
from openphysics.capabilities.literature.latex import (
    CACHE_FILENAME,
    CACHE_VERSION,
    INDEX_METHOD_LATEX_PROBE,
    EqRecord,
    IndexMeta,
    _cache_fresh,
    _load_cache,
    _load_or_build,
    _save_cache,
    _source_digest,
)


MAIN = "main.tex"
# The compile probe's own metadata: this suite is about the LaTeX path, whose
# maps are compiled and not PDF-verified.
PROBE_META = IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=True)


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / MAIN).write_text(
        r"\documentclass{article}\begin{document}\end{document}", encoding="utf-8"
    )
    return folder


def _records() -> list[EqRecord]:
    return [EqRecord(number="1", file=MAIN, line=10, label="eq:foo")]


def _save(source_dir: Path) -> Path:
    cache_path = source_dir / CACHE_FILENAME
    _save_cache(
        cache_path,
        _records(),
        source_hash=_source_digest(source_dir, MAIN),
        meta=PROBE_META,
    )
    return cache_path


def test_save_cache_persists_version_and_digest(source_dir: Path) -> None:
    cache_path = _save(source_dir)
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert data["version"] == CACHE_VERSION
    assert data["source_hash"] == _source_digest(source_dir, MAIN)
    # Which indexer built the map travels with it, so a cache *hit* can report
    # the same provenance the build did.
    assert data["metadata"]["adapter"] == INDEX_METHOD_LATEX_PROBE
    assert data["metadata"]["verified"] is False
    # The retired preamble_stamp key is gone: the eqmap no longer depends on the
    # project preamble (source papers are self-contained).
    assert "preamble_stamp" not in data


def test_cache_fresh_true_for_matching_digest(source_dir: Path) -> None:
    cache_path = _save(source_dir)
    assert _cache_fresh(source_dir, cache_path, MAIN) is True


def test_cache_fresh_false_on_old_version(source_dir: Path) -> None:
    """A v1 cache stored injected-copy line numbers; it must not be trusted."""
    cache_path = source_dir / CACHE_FILENAME
    cache_path.write_text(
        json.dumps({"version": 1, "records": []}, indent=2), encoding="utf-8"
    )
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_when_version_absent(source_dir: Path) -> None:
    """A cache file lacking a version field is stale (pre-versioning shape)."""
    cache_path = source_dir / CACHE_FILENAME
    cache_path.write_text(json.dumps({"records": []}, indent=2), encoding="utf-8")
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_when_digest_absent(source_dir: Path) -> None:
    """A cache written before the content gate carries no digest, so its
    freshness is unverifiable — it rebuilds once rather than being trusted."""
    cache_path = source_dir / CACHE_FILENAME
    cache_path.write_text(
        json.dumps({"version": CACHE_VERSION, "records": []}, indent=2),
        encoding="utf-8",
    )
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_when_source_content_changed(source_dir: Path) -> None:
    cache_path = _save(source_dir)
    (source_dir / MAIN).write_text(r"\documentclass{article}% edited", encoding="utf-8")
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_when_a_sub_file_appears(source_dir: Path) -> None:
    """A multi-file paper: a new `\\input`ed sub-file changes the compile."""
    cache_path = _save(source_dir)
    (source_dir / "section.tex").write_text(r"\section{New}", encoding="utf-8")
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_when_a_sub_file_is_removed(source_dir: Path) -> None:
    (source_dir / "section.tex").write_text(r"\section{Old}", encoding="utf-8")
    cache_path = _save(source_dir)
    (source_dir / "section.tex").unlink()
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_cache_fresh_false_for_a_different_main_file(source_dir: Path) -> None:
    """The eqmap is the numbering *that* compile produced; a different main file
    is a different map over the same bytes."""
    (source_dir / "other.tex").write_text(r"\documentclass{article}", encoding="utf-8")
    cache_path = _save(source_dir)
    assert _cache_fresh(source_dir, cache_path, "other.tex") is False


def test_the_stale_case_mtime_could_not_see(source_dir: Path) -> None:
    """C65's actual bug: a re-fetched source tree carrying archive mtimes
    *older* than the cache. mtime reads that as fresh; content does not."""
    cache_path = _save(source_dir)
    cache_mtime = cache_path.stat().st_mtime
    (source_dir / MAIN).write_text(
        r"\documentclass{revtex4-2}\begin{document}\end{document}", encoding="utf-8"
    )
    # An archive timestamp from well before the cache was written.
    os.utime(source_dir / MAIN, (cache_mtime - 10_000, cache_mtime - 10_000))
    assert (source_dir / MAIN).stat().st_mtime < cache_mtime
    assert _cache_fresh(source_dir, cache_path, MAIN) is False


def test_an_untouched_tree_stays_fresh_whatever_the_mtimes(source_dir: Path) -> None:
    """The other direction: content unchanged, so a newer source mtime — a
    re-fetch of identical bytes, a touch — costs no rebuild."""
    cache_path = _save(source_dir)
    cache_mtime = cache_path.stat().st_mtime
    os.utime(source_dir / MAIN, (cache_mtime + 10_000, cache_mtime + 10_000))
    assert _cache_fresh(source_dir, cache_path, MAIN) is True


def test_digest_is_stable_across_reads(source_dir: Path) -> None:
    assert _source_digest(source_dir, MAIN) == _source_digest(source_dir, MAIN)


def test_digest_frames_paths_so_a_rename_is_a_change(source_dir: Path) -> None:
    """Path and byte length are framed into the digest, so moving bytes between
    files — or renaming one — cannot collide with the original."""
    (source_dir / "a.tex").write_text("XY", encoding="utf-8")
    before = _source_digest(source_dir, MAIN)
    (source_dir / "a.tex").rename(source_dir / "b.tex")
    assert _source_digest(source_dir, MAIN) != before


def test_digest_is_none_for_an_unreadable_tree(tmp_path: Path) -> None:
    """Unverifiable is not fresh: the caller rebuilds."""
    missing = tmp_path / "gone"
    assert _source_digest(missing, MAIN) is None
    assert _cache_fresh(missing, missing / CACHE_FILENAME, MAIN) is False


def test_cache_fresh_false_when_missing(source_dir: Path) -> None:
    assert _cache_fresh(source_dir, source_dir / CACHE_FILENAME, MAIN) is False


def test_load_cache_round_trips_records(source_dir: Path) -> None:
    cache_path = _save(source_dir)
    loaded, meta = _load_cache(cache_path)
    assert len(loaded) == 1
    assert loaded[0].number == "1"
    assert loaded[0].label == "eq:foo"
    # A cache hit reports the adapter recorded at build time, not a guess.
    assert (meta.adapter, meta.verified) == (INDEX_METHOD_LATEX_PROBE, False)


def test_digest_is_taken_before_the_compile(
    source_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_load_or_build`` hashes the inputs *before* handing them to the compile.

    A tree edited while the compile runs must not be stamped as the compiled
    state: hashing afterwards would mark the resulting map fresh for source it
    never saw. Taken beforehand, such an edit simply fails the next freshness
    check, which is what this asserts end to end.
    """
    pre_mutation_digest = _source_digest(source_dir, MAIN)

    def _mutating_build(build_dir, main_tex, latex_argv):  # type: ignore[no-untyped-def]
        (build_dir / MAIN).write_text(
            r"\documentclass{article}% edited mid-compile", encoding="utf-8"
        )
        return _records(), True, [], [], None

    monkeypatch.setattr(lit_latex, "_build", _mutating_build)
    cache_path = source_dir / CACHE_FILENAME
    records, cache_hit, built, meta = _load_or_build(
        source_dir=source_dir,
        main_tex=MAIN,
        cache_path=cache_path,
        pdf_path=source_dir / "paper.pdf",  # absent: the scan cannot verify
        latex_argv=[__file__],  # any existing file passes the executable check
        paper_key="Test:2026",
    )

    assert (cache_hit, built) == (False, True)
    assert meta.adapter == INDEX_METHOD_LATEX_PROBE
    assert len(records) == 1
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    # The recorded hash is the source as it entered the compile, not as the
    # mid-flight edit left it.
    assert data["source_hash"] == pre_mutation_digest
    assert data["source_hash"] != _source_digest(source_dir, MAIN)
    # So the very next read rebuilds rather than serving a map built from bytes
    # that are no longer on disk.
    assert _cache_fresh(source_dir, cache_path, MAIN) is False
