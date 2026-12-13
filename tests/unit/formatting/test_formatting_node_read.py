"""`format_node` read surface: `paper_references` round-trip.

Agents write `paper_references` on prenodes/nodes; the node read
renders them back so a critic's literature cross-reference can see which
papers a node cites. Empty stays elided like every other empty field line.
"""

from __future__ import annotations

from openphysics.common import NodeRecord
from openphysics.formatting import format_node


def _node(**extra) -> NodeRecord:
    base: dict = dict(
        label="ONE_LOOP_BETA_FUNCTION",
        description="One-loop beta function",
        content="beta(lambda) = 3 lambda^2 / (16 pi^2)",
        status="provisional",
        review_state="unreviewed",
        reviewed_at=None,
        reviewed_by=None,
        flagged=False,
        flag_reason=None,
        created_at="2026-07-03T09:00:00Z",
        updated_at="2026-07-05T14:00:00Z",
        status_changed_at="2026-07-03T09:00:00Z",
        status_changed_by="agent",
    )
    base.update(extra)
    return NodeRecord(**base)


def test_paper_references_render_on_the_node_read() -> None:
    rendered = format_node(
        _node(
            assumptions=["MS-bar scheme"],
            paper_references=["peskinSchroeder:ch10.tex:212:10.2"],
        )
    )
    lines = rendered.splitlines()
    assert "Paper references: peskinSchroeder:ch10.tex:212:10.2" in lines
    # Reads in the declared-metadata block, directly after Assumptions.
    assert lines.index("Paper references: peskinSchroeder:ch10.tex:212:10.2") == (
        lines.index("Assumptions: MS-bar scheme") + 1
    )


def test_empty_paper_references_elide() -> None:
    rendered = format_node(_node())
    assert "Paper references" not in rendered
