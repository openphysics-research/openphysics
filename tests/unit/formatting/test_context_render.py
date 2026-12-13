"""`format_context`'s description cap and batch memory.

One context is a whole-cone read, and a batch of entry points into one
connected graph repeats the shared ancestry once per label. The cap bounds
each upstream description at the house elision; the `seen` set renders a node
in full the first time a batch reaches it and as its label afterwards.
"""

from __future__ import annotations

from openphysics.formatting import format_context
from openphysics.navigation import ContextEntry, ContextResult


def _context(label: str, *entries: tuple[str, str, int]) -> ContextResult:
    return ContextResult(
        label=label,
        cumulative_variables={},
        cumulative_assumptions={},
        available_results=[ContextEntry(l, d, n) for l, d, n in entries],
        shadowing_warnings=[],
    )


def test_description_cap_cuts_each_result_line_with_the_house_marker() -> None:
    long = "a" * 50
    rendered = format_context(_context("T", ("UP", long, 1)), description_cap=20)

    assert rendered.splitlines() == [
        "Context for T",
        "Available results:",
        f"- dist=1 UP: {'a' * 20}… (+30 chars)",
    ]


def test_no_cap_leaves_descriptions_whole() -> None:
    long = "a" * 50
    rendered = format_context(_context("T", ("UP", long, 1)))
    assert f"- dist=1 UP: {long}" in rendered


def test_seen_renders_a_shared_upstream_node_once_per_batch() -> None:
    seen: set[str] = set()
    first = format_context(
        _context("A", ("ROOT", "the shared root", 1), ("MID", "a middle result", 2)),
        seen=seen,
    )
    second = format_context(
        _context("B", ("ROOT", "the shared root", 1), ("OTHER", "b's own", 1)),
        seen=seen,
    )

    assert "- dist=1 ROOT: the shared root" in first
    assert "- dist=2 MID: a middle result" in first
    assert "- dist=1 ROOT [seen above]" in second
    assert "the shared root" not in second
    assert "- dist=1 OTHER: b's own" in second
    assert seen == {"ROOT", "MID", "OTHER"}


def test_without_seen_every_read_is_whole() -> None:
    rendered = format_context(_context("A", ("ROOT", "the shared root", 1)))
    assert "[seen above]" not in rendered
