from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities import provenance
from openphysics.capabilities.base import ComputeResult
from openphysics.capabilities.provenance import write_run_sidecar


def _result(**overrides: object) -> ComputeResult:
    base: dict[str, object] = dict(
        output="result value",
        output_form="plain",
        backend="mathematica",
        input="1 + 1",
        success=True,
        warnings=[],
        error=None,
        duration_ms=42,
        source_kind="script",
        provenance={"version": "14.0.0", "seed_initial": "123", "seed_final": "123"},
    )
    base.update(overrides)
    return ComputeResult(**base)  # type: ignore[arg-type]


def test_sidecar_written_beside_script_with_metadata_and_output(tmp_path: Path) -> None:
    script = tmp_path / "calc.wl"
    script.write_text("1 + 1\n", encoding="utf-8")

    path = write_run_sidecar(
        _result(warnings=["Solve::ifun"]), script_path=script, tool="Mathematica"
    )

    assert path is not None
    assert path.parent == tmp_path / "outputs"
    assert path.name.startswith("calc-") and path.suffix == ".txt"
    text = path.read_text(encoding="utf-8")
    assert "tool: Mathematica" in text
    assert "status: ok" in text
    assert "duration_ms: 42" in text
    assert "version: 14.0.0" in text
    assert "seed_initial: 123" in text
    assert "seed_final: 123" in text
    assert "----- output -----\nresult value" in text
    assert "----- warnings -----\nSolve::ifun" in text


def test_error_run_records_status_and_error_block(tmp_path: Path) -> None:
    script = tmp_path / "calc.wl"
    script.write_text("bad\n", encoding="utf-8")

    path = write_run_sidecar(
        _result(success=False, error="wolframscript exited with code 1", provenance=None),
        script_path=script,
        tool="Mathematica",
    )

    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "status: error" in text
    assert "----- error -----\nwolframscript exited with code 1" in text


def test_filename_increments_on_collision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provenance, "_timestamp_stem", lambda: "20260707-143205-812")
    script = tmp_path / "calc.wl"
    script.write_text("1\n", encoding="utf-8")

    first = write_run_sidecar(_result(), script_path=script, tool="Mathematica")
    second = write_run_sidecar(_result(), script_path=script, tool="Mathematica")

    assert first is not None and second is not None
    assert first.name == "calc-20260707-143205-812.txt"
    assert second.name == "calc-20260707-143205-812-(1).txt"


def test_unwritable_outputs_returns_none(tmp_path: Path) -> None:
    script = tmp_path / "calc.wl"
    script.write_text("1\n", encoding="utf-8")
    # A file where the outputs/ dir would go makes mkdir raise OSError -> None.
    (tmp_path / "outputs").write_text("not a dir", encoding="utf-8")

    assert write_run_sidecar(_result(), script_path=script, tool="Mathematica") is None
