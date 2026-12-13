"""`check_idempotent` compares the rendered file *set*, not only hashes.

architecture.md §"Harness adapter generator": the two back-to-back passes
assert no on-disk drift. ``written_files`` holds only targets still on disk
after a pass, so a target the first pass wrote and the second dropped is a
disappearance — it has to be reported, not fall out of the comparison.

The two passes are two *renders* of one composition, not two regenerations:
composed bundles embed live host-probe substitutions, so composing twice would
put "two composes of one source agree" under the same assertion, and that one
is false by design. Pinned below.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.adapters import generate as gen
from openphysics.adapters.generate import (
    AdapterDriftError,
    HarnessAdapterResult,
    RegenerationResult,
    check_idempotent,
)


def _result(per_harness: dict[str, dict[str, str]]) -> RegenerationResult:
    return RegenerationResult(
        composition=None,  # type: ignore[arg-type]
        per_harness={
            harness: HarnessAdapterResult(
                harness=harness,
                targets=[],
                written_files=dict(files),
                diagnostics=[],
            )
            for harness, files in per_harness.items()
        },
    )


def _two_passes(monkeypatch, first, second) -> None:
    """Stub the compose and the two renders: the comparison is what is tested."""
    passes = iter([_result(first), _result(second)])
    monkeypatch.setattr(
        gen, "_compose_for_harnesses", lambda **kwargs: {"claude_code": object()}
    )
    monkeypatch.setattr(gen, "_render_compositions", lambda *a, **k: next(passes))


def _run(tmp_path: Path):
    return check_idempotent(tmp_path, staff=[], capabilities={})


def test_the_check_composes_once_and_renders_twice(monkeypatch, tmp_path: Path) -> None:
    # The property under test is that rendering is a function of its
    # composition. A second compose would re-resolve the live host-probe
    # substitutions composed bundles embed, and a probe that answers once and
    # times out the next time renders "unavailable" — host weather read as
    # non-idempotent rendering.
    composes = 0
    renders = 0
    stub = _result({"claude_code": {"a.md": "sha-a"}})

    def compose(**kwargs):
        nonlocal composes
        composes += 1
        return {"claude_code": object()}

    def render(*args, **kwargs):
        nonlocal renders
        renders += 1
        return stub

    monkeypatch.setattr(gen, "_compose_for_harnesses", compose)
    monkeypatch.setattr(gen, "_render_compositions", render)
    _run(tmp_path)
    assert (composes, renders) == (1, 2)


def test_identical_passes_do_not_drift(monkeypatch, tmp_path: Path) -> None:
    files = {"claude_code": {"a.md": "sha-a", "b.md": "sha-b"}}
    _two_passes(monkeypatch, files, files)
    assert _run(tmp_path) is not None


def test_a_target_dropped_by_the_second_pass_is_drift(
    monkeypatch, tmp_path: Path
) -> None:
    _two_passes(
        monkeypatch,
        {"claude_code": {"a.md": "sha-a", "stale.md": "sha-stale"}},
        {"claude_code": {"a.md": "sha-a"}},
    )
    with pytest.raises(AdapterDriftError) as excinfo:
        _run(tmp_path)
    assert "stale.md" in str(excinfo.value)
    assert "dropped by the second pass" in str(excinfo.value)


def test_a_target_added_by_the_second_pass_is_drift(
    monkeypatch, tmp_path: Path
) -> None:
    _two_passes(
        monkeypatch,
        {"claude_code": {"a.md": "sha-a"}},
        {"claude_code": {"a.md": "sha-a", "new.md": "sha-new"}},
    )
    with pytest.raises(AdapterDriftError) as excinfo:
        _run(tmp_path)
    assert "new.md" in str(excinfo.value)


def test_a_changed_hash_is_drift(monkeypatch, tmp_path: Path) -> None:
    _two_passes(
        monkeypatch,
        {"claude_code": {"a.md": "sha-one"}},
        {"claude_code": {"a.md": "sha-two"}},
    )
    with pytest.raises(AdapterDriftError) as excinfo:
        _run(tmp_path)
    assert "claude_code:a.md" in str(excinfo.value)


def test_a_harness_dropped_by_the_second_pass_is_drift(
    monkeypatch, tmp_path: Path
) -> None:
    _two_passes(
        monkeypatch,
        {"claude_code": {"a.md": "sha-a"}, "codex": {"b.md": "sha-b"}},
        {"claude_code": {"a.md": "sha-a"}},
    )
    with pytest.raises(AdapterDriftError) as excinfo:
        _run(tmp_path)
    assert "harness codex not present in second pass" in str(excinfo.value)
