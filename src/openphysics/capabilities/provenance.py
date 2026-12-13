"""Provenance sidecar writer shared by the CAS compute capabilities.

A script run (``run_wolfram_script`` / ``run_maple_script``) drops a plain-text
record beside the script under ``outputs/`` so the kernel version, the injected
RNG seed, and the verbatim output survive the transient tool response. This is
latest-run provenance, not the durable graph record.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from .base import ComputeResult


def _timestamp_stem() -> str:
    """Local wall-clock stamp to the millisecond, filename-safe and sortable."""
    now = datetime.now()
    return f"{now.strftime('%Y%m%d-%H%M%S')}-{now.microsecond // 1000:03d}"


def _unique_path(directory: Path, stem: str) -> Path:
    """`<stem>.txt`, or `<stem>-(1).txt`, `-(2)`, … if earlier ones exist."""
    candidate = directory / f"{stem}.txt"
    index = 1
    while os.path.exists(candidate):
        candidate = directory / f"{stem}-({index}).txt"
        index += 1
    return candidate


def _block(title: str, body: str) -> str:
    return f"\n----- {title} -----\n{body}\n" if body else ""


def write_run_sidecar(
    result: ComputeResult, *, script_path: Path, tool: str
) -> Path | None:
    """Write a plain-text provenance record for a script run beside the script.

    Returns the written path, or ``None`` when ``outputs/`` could not be written
    (the caller surfaces that miss to the agent). Never raises.
    """
    try:
        directory = script_path.parent / "outputs"
        directory.mkdir(parents=True, exist_ok=True)
        path = _unique_path(directory, f"{script_path.stem}-{_timestamp_stem()}")

        header = [
            "# OpenPhysics run record",
            f"tool: {tool}",
            f"status: {'ok' if result.success else 'error'}",
            f"timestamp: {datetime.now().astimezone().isoformat(timespec='milliseconds')}",
            f"duration_ms: {'' if result.duration_ms is None else result.duration_ms}",
            f"script: {script_path}",
            f"output_form: {result.output_form}",
        ]
        # Which kernel ran this, reached how. Recorded on failures too — a
        # result that diverged from an earlier run is diagnosed from exactly
        # this line, and the provenance block below is populated only on runs
        # that completed.
        if result.kernel:
            header.append(f"kernel: {result.kernel}")
        if result.kernel_route:
            header.append(f"kernel_route: {result.kernel_route}")
        for key, value in (result.provenance or {}).items():
            header.append(f"{key}: {value}")

        parts = [
            "\n".join(header),
            _block("output", result.output),
            _block("notes", "\n".join(result.notes)),
            _block("warnings", "\n".join(result.warnings)),
            _block("error", result.error or ""),
        ]
        path.write_text("".join(parts).rstrip() + "\n", encoding="utf-8")
        return path
    except OSError:
        return None
