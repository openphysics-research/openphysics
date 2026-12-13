"""``format_comm_get_report`` — the Analyst judgment keys on a full read.

The Analyst is the one role with a custom report shape
(behavior_rule.analyst_report_shape); its judgment rides as top-level payload
keys ``comm.write_report`` persists verbatim. These render only on a full read
(the decision-view trim omits them), in the fragment's documented order, and
absent/empty keys render nothing. A generic report is unchanged.
"""

from __future__ import annotations

from openphysics.formatting import format_comm_get_report


def _report(payload: dict) -> dict:
    return {"id": "report-1", "kind": "report", "role_set": "analyst",
            "round": None, "payload": payload}


def _analyst_payload() -> dict:
    return {
        "summary": "feasibility check",
        "question": "is target X feasible?",
        "graph_answer": "yes, two nodes away",
        "reasoning": "closure holds on the upstream cone",
        "sufficiency": "partial",
        "referenced_nodes": ["NODE_A", "NODE_B"],
        "feasibility": "medium",
        "verification_frontier_distance": 2,
        "suggested_plan": [
            {"order": 1, "description": "derive the propagator"},
            {"order": 2, "description": "cross-check the limit"},
        ],
        "delta_to_close_gap": "one missing coupling",
        "plan_assumptions": ["coupling is small", "tree-level only"],
    }


def test_full_analyst_report_renders_all_judgment_keys_in_order() -> None:
    rendered = format_comm_get_report(_report(_analyst_payload()))
    for expected in (
        "Question: is target X feasible?",
        "Graph answer: yes, two nodes away",
        "Reasoning: closure holds on the upstream cone",
        "Sufficiency: partial",
        "Referenced nodes: NODE_A, NODE_B",
        "Feasibility: medium",
        "Verification frontier distance: 2",
        "Suggested Stages:",
        "  1. derive the propagator",
        "  2. cross-check the limit",
        "Delta to close gap: one missing coupling",
        "Plan assumptions:",
        "  - coupling is small",
        "  - tree-level only",
    ):
        assert expected in rendered
    # Documented order preserved.
    idx = [rendered.index(s) for s in (
        "Question:", "Graph answer:", "Reasoning:", "Sufficiency:",
        "Referenced nodes:", "Feasibility:", "Verification frontier distance:",
        "Suggested Stages:", "Delta to close gap:", "Plan assumptions:",
    )]
    assert idx == sorted(idx)


def test_recommended_targets_render_last_with_per_entry_fields() -> None:
    payload = _analyst_payload()
    payload["recommended_targets"] = [
        {
            "label": "FALLOFF_SUBLEADING",
            "deliverables": ["node establishing the subleading falloff"],
            "dependencies": ["FALLOFF_LEADING"],
            "rationale": "leading order alone cannot separate the hypotheses",
            "assumptions": ["massless matter"],
            "existing_node_inputs": ["NODE_A"],
            "decision_unlocked": "whether the soft-theorem route is viable",
        },
        "bare-string entry survives",
    ]
    rendered = format_comm_get_report(_report(payload))
    for expected in (
        "Recommended targets:",
        "  - FALLOFF_SUBLEADING — decides: whether the soft-theorem route is viable",
        "    deliverables: node establishing the subleading falloff",
        "    dependencies: FALLOFF_LEADING",
        "    existing node inputs: NODE_A",
        "    rationale: leading order alone cannot separate the hypotheses",
        "    assumptions: massless matter",
        "  - bare-string entry survives",
    ):
        assert expected in rendered
    assert rendered.index("Plan assumptions:") < rendered.index("Recommended targets:")


def test_verification_frontier_distance_zero_renders() -> None:
    # 0 is a meaningful distance (at the frontier), not an absent value.
    rendered = format_comm_get_report(
        _report({"summary": "s", "verification_frontier_distance": 0})
    )
    assert "Verification frontier distance: 0" in rendered


def test_absent_analyst_keys_render_nothing() -> None:
    rendered = format_comm_get_report(_report({"summary": "plain analyst summary"}))
    for label in (
        "Question:", "Graph answer:", "Reasoning:", "Sufficiency:",
        "Referenced nodes:", "Feasibility:", "Verification frontier distance:",
        "Suggested Stages:", "Delta to close gap:", "Plan assumptions:",
        "Recommended targets:",
    ):
        assert label not in rendered


def test_generic_report_unchanged() -> None:
    # A non-Analyst report carries none of the judgment keys.
    rendered = format_comm_get_report(_report({
        "summary": "calculation done",
        "blocked": False,
        "incomplete": False,
    }))
    assert "Summary: calculation done" in rendered
    assert "Status: complete" in rendered
    assert "Question:" not in rendered
    assert "Suggested Stages:" not in rendered


def test_malformed_suggested_plan_does_not_crash() -> None:
    # Unschema'd LLM output: missing keys / non-Mapping items must not raise.
    rendered = format_comm_get_report(_report({
        "summary": "s",
        "suggested_plan": [
            {"description": "no order key"},
            {"order": 2},
            "bare string Stage",
        ],
    }))
    assert "Suggested Stages:" in rendered
    assert "- no order key" in rendered
    assert "2. " in rendered
    assert "- bare string Stage" in rendered


def test_recommended_target_string_fields_render_as_one_item() -> None:
    """A field the analyst wrote as one string is one item — not a
    semicolon-joined sequence of its characters — and ``suggested_stages``
    renders in order."""
    payload = _analyst_payload()
    payload["recommended_targets"] = [
        {
            "label": "TTO_STRUCTURE",
            "deliverables": "The stress-tensor multiplet structure through order two.",
            "dependencies": "OPE_CONVENTIONS",
            "suggested_stages": [
                "Given the OPE conventions, fix the two-point normalisation.",
                "Given the normalisation, establish the three-point structure.",
            ],
        }
    ]
    rendered = format_comm_get_report(_report(payload))
    assert (
        "    deliverables: The stress-tensor multiplet structure through order two."
        in rendered
    )
    assert "T; h; e" not in rendered
    assert "    dependencies: OPE_CONVENTIONS" in rendered
    assert "    suggested stages:" in rendered
    assert "      1. Given the OPE conventions, fix the two-point normalisation." in rendered
    assert "      2. Given the normalisation, establish the three-point structure." in rendered


def test_a_bare_string_under_each_list_key_is_one_item() -> None:
    """The three judgment keys an Analyst may write as one string. Iterating a
    string yields its characters, which rendered one bullet, one stage or one
    joined label per character."""
    rendered = format_comm_get_report(_report({
        "plan_assumptions": "abc def",
        "referenced_nodes": "XY",
        "suggested_plan": "st",
    }))
    lines = rendered.splitlines()

    assert "Referenced nodes: XY" in lines
    assert lines[lines.index("Suggested Stages:") + 1] == "  - st"
    assert lines[lines.index("Plan assumptions:") + 1] == "  - abc def"
    assert "  - s" not in lines
    assert "  - a" not in lines
    assert "Referenced nodes: X, Y" not in lines


def test_lists_under_the_list_keys_render_as_before() -> None:
    rendered = format_comm_get_report(_report({
        "referenced_nodes": ["NODE_A", "NODE_B"],
        "suggested_plan": [
            {"order": 1, "description": "derive the propagator"},
            "bare string stage",
        ],
        "plan_assumptions": ["coupling is small", "tree-level only"],
    }))
    lines = rendered.splitlines()

    assert "Referenced nodes: NODE_A, NODE_B" in lines
    head = lines.index("Suggested Stages:")
    assert lines[head + 1:head + 3] == [
        "  1. derive the propagator",
        "  - bare string stage",
    ]
    head = lines.index("Plan assumptions:")
    assert lines[head + 1:head + 3] == ["  - coupling is small", "  - tree-level only"]


def test_a_value_that_is_neither_list_nor_string_raises_nothing() -> None:
    rendered = format_comm_get_report(_report({
        "referenced_nodes": 7,
        "suggested_plan": 2,
        "plan_assumptions": 3.5,
    }))
    lines = rendered.splitlines()

    assert "Referenced nodes: 7" in lines
    assert lines[lines.index("Suggested Stages:") + 1] == "  - 2"
    assert lines[lines.index("Plan assumptions:") + 1] == "  - 3.5"


def _rows_under(lines: list[str], header: str) -> list[str]:
    """The indented rows under ``header``, up to the next unindented line."""
    rows: list[str] = []
    for line in lines[lines.index(header) + 1:]:
        if not line.startswith("  "):
            break
        rows.append(line)
    return rows


def test_a_bare_string_under_recommended_targets_is_one_item() -> None:
    rendered = format_comm_get_report(_report({"recommended_targets": "none"}))
    lines = rendered.splitlines()

    assert _rows_under(lines, "Recommended targets:") == ["  - none"]


def test_a_number_under_recommended_targets_raises_nothing() -> None:
    rendered = format_comm_get_report(_report({"recommended_targets": 3}))
    lines = rendered.splitlines()

    assert _rows_under(lines, "Recommended targets:") == ["  - 3"]


def test_a_lone_mapping_under_each_list_key_is_one_entry() -> None:
    """A lone stage renders as the stage and a lone target as the target; under
    the other two keys the mapping is one item."""
    referenced = {"NODE_A": "the input"}
    assumption = {"coupling": "small"}
    rendered = format_comm_get_report(_report({
        "referenced_nodes": referenced,
        "suggested_plan": {"order": 1, "description": "derive the propagator"},
        "plan_assumptions": assumption,
        "recommended_targets": {
            "label": "FALLOFF_SUBLEADING",
            "decision_unlocked": "whether the soft-theorem route is viable",
            "dependencies": ["FALLOFF_LEADING"],
        },
    }))
    lines = rendered.splitlines()

    assert f"Referenced nodes: {referenced}" in lines
    assert _rows_under(lines, "Suggested Stages:") == ["  1. derive the propagator"]
    assert _rows_under(lines, "Plan assumptions:") == [f"  - {assumption}"]
    assert _rows_under(lines, "Recommended targets:") == [
        "  - FALLOFF_SUBLEADING — decides: whether the soft-theorem route is viable",
        "    dependencies: FALLOFF_LEADING",
    ]
