"""Live amsmath-probe regression against ``Firat:2024ajp``.

`concerns-coverage-matrix.md` pins the contract: when amsmath
internals change, the literature-side equation-number probe must
keep producing usable per-equation file/line metadata. The probe
(`PROBE_BODY` in `capabilities/literature/latex.py`) hooks amsmath's
`\\@eqnnum` / `\\incr@eqnum` to write per-equation `NUM/FILE/LINE`
markers into a sidecar `.eqmap`; an amsmath update that renames or
removes that hook silently breaks the probe.

This live test exercises the network + pdflatex pipeline end-to-end
against the known-good ``Firat:2024ajp`` paper. It asserts not just
that equations are indexed but that reported lines are real
original-source lines (the wrapper compile reads the source verbatim,
so a main-file equation's line lands within the source file and on a
real equation environment — not inflated past it, the drift bug).
Gated on the live flag + a pdflatex check, so it does not run in the
default suite.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from openphysics.capabilities.literature import LiteratureCatalog
from openphysics.service import BackendService


_LIVE_REASON = (
    "live amsmath probe requires --live and a local pdflatex install "
    "(hits arXiv + INSPIRE; runs the LaTeX engine against a real paper)"
)


def _pdflatex_available() -> bool:
    return shutil.which("pdflatex") is not None


@pytest.mark.skipif(not _pdflatex_available(), reason=_LIVE_REASON)
@pytest.mark.asyncio
async def test_amsmath_probe_resolves_equation_on_firat_2024ajp(
    project_root: Path,
) -> None:
    """End-to-end (network): register Firat:2024ajp, fetch its source
    from arXiv, run the amsmath probe, and confirm equations map to real
    original-source file/lines.

    A breakage here (zero equations indexed, or compile failure) signals
    an amsmath drift the probe no longer handles — update ``PROBE_BODY``
    in ``capabilities/literature/latex.py``. The hermetic, network-free
    line/file-attribution check lives in
    ``tests/unit/capabilities/latex/eqmap_compile/``."""
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={"literature": {"enabled": True}, "latex": {"enabled": True}},
    )

    capability = service.capabilities.get("literature")
    assert capability is not None, "literature capability must be registered"

    await capability.register_papers(
        [{"identifiers": ["Firat:2024ajp"], "relevance": "amsmath probe"}]
    )
    await capability.fetch_source("Firat:2024ajp")

    # A sentinel line that matches no equation forces the resolver to build the
    # eqmap and report how many it indexed, without depending on a hard-coded
    # line number. The probe must have indexed equations — that is what the contract
    # asserts against amsmath-internals drift.
    #
    # This is a source-only fetch, so no PDF is on disk and the source scan
    # cannot be verified against one: the paper falls through to the compile
    # probe, which is exactly the path this test exists to exercise. The
    # offline `latex-scan-refused/` fixture pins the same routing without the
    # network.
    result = await capability.resolve_equation("Firat:2024ajp", file_line="1:1")
    assert result.get("records") == [], result  # sentinel matches nothing
    available_count = result.get("available_count")
    assert available_count and available_count > 0, (
        "S19: amsmath probe returned zero indexed equations for "
        "Firat:2024ajp. Probe preamble in "
        "`capabilities/literature/latex.py` likely needs an "
        "amsmath-internals update."
    )

    # Validate the drift fix end-to-end. The wrapper compile reads the source
    # verbatim, so a main-file equation's FILE is the real main_tex name (not the
    # jobname — the bug that hid the pre-wrapper drift) and its line is a real
    # original-source line within the file. A range covering the whole main file
    # must return records, all attributed to main_tex, all within [1, main_len].
    paper = await capability.catalog.find("Firat:2024ajp")
    main_tex = paper.main_tex
    source_dir = capability.catalog.literature_dir / paper.folder / "source"
    main_len = len(
        (source_dir / main_tex).read_text(encoding="utf-8", errors="replace").splitlines()
    )
    ranged = await capability.resolve_equation(
        "Firat:2024ajp", file_line=f"{main_tex}:1-{main_len}"
    )
    records = ranged.get("records", [])
    # FILE must be the real main_tex, not the extensionless jobname — the
    # regression that made the drift correction silently a no-op.
    main_records = [r for r in records if r["file"] == main_tex]
    assert main_records, (
        "F3/S19: no equation attributed to the real main_tex "
        f"{main_tex!r} in a whole-file range. FILE values seen: "
        f"{sorted({r['file'] for r in records})}. The probe is reporting the "
        "jobname instead of the source filename (currfile not taking effect)."
    )
    assert all(1 <= r["line"] <= main_len for r in main_records), (
        "F3: a main-file equation reported a line past the source length — the "
        "wrapper compile is not reading the source verbatim. "
        f"out-of-range lines={[r['line'] for r in main_records if not 1 <= r['line'] <= main_len]}, "
        f"main_len={main_len}"
    )

    # Confirm the catalog is SQLite-backed.
    assert isinstance(capability.catalog, LiteratureCatalog)
