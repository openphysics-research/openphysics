"""Agent-facing write/compute formatter tests.

These tests pin the contract that mutating tools return *compact*
confirmations rather than echoing the caller's content back. Echoing tool
inputs to the agent is pure context duplication and is treated as a defect.
"""

from __future__ import annotations

from openphysics.common import DraftHandleRecord, NodeRecord
from openphysics.formatting import (
    format_delete_node,
    format_evaluate_wolfram,
    format_flag_node,
    format_list_wolfram_libraries,
    format_judge_node,
    format_run_wolfram_script,
    format_store_node,
    format_store_nodes_batch,
    format_store_prenode,
    format_store_prenodes_batch,
    format_unflag_node,
)
from openphysics.store import (
    BatchItemOutcome,
    BatchWriteResult,
    DeleteResult,
    DraftWriteResult,
    NodeWriteResult,
)


def _node(label: str = "GAUSSIAN", *, status: str = "provisional", deps: int = 0, tags: int = 3) -> NodeRecord:
    return NodeRecord(
        label=label,
        description="A long description that should NOT be echoed back to the agent.",
        content=r"$$I = \int e^{-x^2} dx$$" * 50,  # large content — must NOT appear in output
        status=status,
        review_state="unreviewed",
        reviewed_at=None,
        reviewed_by=None,
        flagged=False,
        flag_reason=None,
        created_at="2026-04-28T10:00:00Z",
        updated_at="2026-04-28T10:00:00Z",
        status_changed_at="2026-04-28T10:00:00Z",
        status_changed_by="agent",
        notes="",
        dependencies=[f"DEP_{i}" for i in range(deps)],
        tags=[f"tag{i}" for i in range(tags)],
        variables_introduced=["I"],
        variables_used=[],
        assumptions=[],
    )


def test_format_store_node_minimal_confirmation() -> None:
    """The agent gets the bare minimum: action verb, label, status, plus any
    warnings. No counts, no echoed content/description."""
    node = _node(label="GAUSSIAN_INTEGRAL_STANDARD", deps=2, tags=3)
    result = NodeWriteResult(node=node, warnings=["soft warning"])
    rendered = format_store_node(result)

    assert rendered.startswith("Stored GAUSSIAN_INTEGRAL_STANDARD [provisional].")
    assert "soft warning" in rendered
    # No counts of any kind — agent supplied these inputs
    assert "deps=" not in rendered
    assert "tags=" not in rendered
    assert "intro=" not in rendered
    # And of course no content/description echo
    assert r"\int e^{-x^2}" not in rendered
    assert "A long description" not in rendered


def test_format_store_node_uses_updated_verb_for_existing_node_writes() -> None:
    node = _node(label="UPDATED")
    result = NodeWriteResult(
        node=node,
        warnings=[],
        operation="update",
        direct_downstream=["A", "B"],
    )
    rendered = format_store_node(result)
    assert rendered.startswith("Updated UPDATED [provisional].")
    # Navigation renders once, from the structured field — never as a warning.
    assert "Direct downstream: A, B." in rendered


def test_format_store_node_noop_when_no_fields_changed() -> None:
    node = _node(label="UNCHANGED")
    result = NodeWriteResult(node=node, warnings=[], operation="noop")
    assert format_store_node(result).startswith("Unchanged UNCHANGED [provisional].")


def test_format_store_prenode_compact() -> None:
    # Stored handles and prenode labels carry the addressable draft: form.
    draft = DraftHandleRecord(
        draft_handle="draft:ALPHA",
        resolution_state="open",
        resolution_note=None,
        created_at="2026-04-28T10:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label="draft:ALPHA",
    )
    node = _node(label="draft:ALPHA", status="prenode")
    result = DraftWriteResult(draft=draft, node=node, warnings=[])
    rendered = format_store_prenode(result)

    assert "draft:ALPHA" in rendered
    assert "ALPHA" in rendered
    assert r"\int e^{-x^2}" not in rendered


def _prenode_result(description: str, content: str) -> DraftWriteResult:
    draft = DraftHandleRecord(
        draft_handle="draft:S3",
        resolution_state="open",
        resolution_note=None,
        created_at="2026-04-28T10:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label="draft:S3",
        description=description,
        content=content,
    )
    return DraftWriteResult(draft=draft, node=None, warnings=[])


def test_format_store_prenode_confirm_carries_the_stored_digest() -> None:
    # The author verifies the write from the confirm rather than reading the
    # prenode back: the description head and the content length are what the
    # write-confirm convention allows — never the body the caller supplied.
    result = _prenode_result("Two-loop sunset counterterm", "x" * 1234)

    rendered = format_store_prenode(result)

    assert rendered == (
        'Stored draft:S3 — "Two-loop sunset counterterm" (content 1234 chars).'
    )


def test_format_store_prenode_digest_elides_a_long_description() -> None:
    result = _prenode_result("D" * 200, "body")

    rendered = format_store_prenode(result)

    assert rendered == f'Stored draft:S3 — "{"D" * 40}…" (content 4 chars).'


def test_format_store_prenode_digest_keeps_the_description_on_one_line() -> None:
    result = _prenode_result("first\n  - draft:FORGED: second", "body")

    rendered = format_store_prenode(result)

    assert rendered.splitlines() == [
        'Stored draft:S3 — "first - draft:FORGED: second" (content 4 chars).'
    ]


def test_format_store_prenodes_batch_carries_a_digest_per_item() -> None:
    rendered = format_store_prenodes_batch(
        [_prenode_result("First draft", "aa"), _prenode_result("Second draft", "bbb")]
    )

    assert rendered.splitlines() == [
        "Batch result (2 prenodes stored):",
        '  - Stored draft:S3 — "First draft" (content 2 chars)',
        '  - Stored draft:S3 — "Second draft" (content 3 chars)',
    ]


def test_format_store_nodes_batch_lists_all_without_content() -> None:
    nodes = [_node(label="NODE_A"), _node(label="NODE_B"), _node(label="NODE_C")]
    result = BatchWriteResult(
        nodes=nodes,
        per_node_warnings={},
        warnings=[],
        per_node_operation={"NODE_A": "create", "NODE_B": "update", "NODE_C": "noop"},
    )
    rendered = format_store_nodes_batch(result)

    assert "1 stored, 1 updated, 1 unchanged" in rendered
    assert "Stored NODE_A [provisional]" in rendered
    assert "Updated NODE_B [provisional]" in rendered
    assert "Unchanged NODE_C [provisional]" in rendered
    assert r"\int e^{-x^2}" not in rendered
    assert "deps=" not in rendered
    assert "tags=" not in rendered


def test_format_store_nodes_batch_renders_the_stored_failed_and_skipped_sets() -> None:
    """A partial batch has three outcomes and the render carries all three: the
    caller reads what landed, what to fix, and what is waiting on the fix,
    each addressed by the position it sent the item in."""
    result = BatchWriteResult(
        nodes=[_node(label="NODE_A")],
        per_node_operation={"NODE_A": "create"},
        failed=[
            BatchItemOutcome(
                index=1,
                label="F2_NORM",
                reason=(
                    "Stable dependency not found: F9 — not in the graph and not "
                    "among this batch's labels."
                ),
            )
        ],
        skipped=[
            BatchItemOutcome(
                index=2, label="F2_APPLY", reason="depends on failed item F2_NORM."
            )
        ],
    )
    rendered = format_store_nodes_batch(result)

    assert "Batch result (1 stored, 1 failed, 1 skipped):" in rendered
    assert "  - Stored NODE_A [provisional]" in rendered
    assert (
        "  - nodes[1] (F2_NORM) failed: Stable dependency not found: F9 — not in "
        "the graph and not among this batch's labels." in rendered
    )
    assert "  - nodes[2] (F2_APPLY) skipped: depends on failed item F2_NORM." in rendered
    assert r"\int e^{-x^2}" not in rendered


def test_format_flag_node_names_the_flag_without_feedback_echo() -> None:
    node = _node(label="FLAGGED", status="provisional")
    result = {
        "judgment_id": "judgment-abc",
        "node_label_snapshot": "FLAGGED",
        "verdict": "WARNING",
        "feedback": r"the integral \int e^{-x^2} is missing a factor of 2",
        "threshold": "WARNING",
        "effects": ["flagged"],
        "node": node,
    }
    rendered = format_flag_node(result)
    assert rendered == "Flagged FLAGGED [provisional]: WARNING."
    assert "judgment-abc" not in rendered
    assert r"\int e^{-x^2}" not in rendered


def test_format_flag_node_below_threshold_names_the_bar() -> None:
    node = _node(label="NOTED", status="provisional")
    result = {
        "judgment_id": "judgment-def",
        "node_label_snapshot": "NOTED",
        "verdict": "MINOR",
        "feedback": "a typo in the prefactor's exponent",
        "threshold": "WARNING",
        "effects": ["recorded"],
        "node": node,
    }
    rendered = format_flag_node(result)
    assert rendered == (
        "Recorded MINOR on NOTED [provisional] — below the flag threshold (WARNING). This verdict raised no flag."
    )
    assert "typo" not in rendered


def test_format_unflag_node_compact() -> None:
    node = _node(label="REVIEWED", status="verified")
    rendered = format_unflag_node(NodeWriteResult(node=node, warnings=[]))
    assert rendered == "Unflagged REVIEWED [verified]."
    assert r"\int e^{-x^2}" not in rendered


def test_format_judge_node_reports_effect_without_feedback_echo() -> None:
    node = _node(label="JUDGED", status="provisional")
    result = {
        "judgment_id": "judgment-abc",
        "node_label_snapshot": "JUDGED",
        "verdict": "NOISSUE",
        "feedback": r"the integral \int e^{-x^2} checks out",
        "effects": ["review_pass"],
        "node": node,
    }
    rendered = format_judge_node(result)
    assert "JUDGED" in rendered
    assert "[provisional]" in rendered
    assert "NOISSUE" in rendered
    assert "review pass recorded" in rendered
    # Internal ids stay internal: the judgment id never renders to the agent.
    assert "judgment-abc" not in rendered
    # No-echo: the feedback the caller just supplied does not render back.
    assert r"\int e^{-x^2}" not in rendered


def test_format_delete_node_summarises_dependents() -> None:
    result = DeleteResult(deleted_label="GONE", affected_dependents=["X", "Y"], warnings=[])
    rendered = format_delete_node(result)
    assert "Deleted GONE" in rendered
    assert "Removed this dependency from X, Y." in rendered
    empty = DeleteResult(deleted_label="LONE", affected_dependents=[], warnings=[])
    assert "No dependents affected." in format_delete_node(empty)




def test_format_evaluate_wolfram_strips_input_and_command_echo() -> None:
    raw = {
        "output": r"\frac{x^3}{3}",
        "output_form": "tex",
        "success": True,
        "warnings": ["Power::indet"],
        "duration_ms": 1234,
        # These fields, present in the full ComputeResult dict, must not survive
        # into the agent-facing rendering.
        "input": "Integrate[x^2, x]",
        "command": ["wolframscript", "-code", "<long scaffolding code>"],
        "backend": "mathematica",
        "sandboxed": True,
        "source_kind": "expression",
        "libraries": [{"name": "ScalarPkg"}],
    }
    rendered = format_evaluate_wolfram(raw)

    assert r"\frac{x^3}{3}" in rendered
    assert "Power::indet" in rendered
    assert "1234 ms" in rendered
    # No echo of input or command scaffolding
    assert "Integrate[x^2, x]" not in rendered
    assert "wolframscript" not in rendered
    assert "long scaffolding" not in rendered
    assert "ScalarPkg" not in rendered  # libraries echo not needed


def test_format_run_wolfram_script_strips_echo() -> None:
    raw = {
        "output": "42",
        "output_form": "plain",
        "success": True,
        "warnings": [],
        "duration_ms": 500,
        "source_path": "/long/path/to/script.wl",
        "command": ["wolframscript", "-file", "<scaffolded>"],
    }
    rendered = format_run_wolfram_script(raw)
    assert "42" in rendered
    assert "/long/path/to/script.wl" not in rendered
    assert "wolframscript" not in rendered



def test_format_list_wolfram_libraries_drops_internal_paths() -> None:
    raw = [
        {
            "kind": "library",
            "name": "FeynCalc",
            "context": "FeynCalc`",
            "path": "/long/path/.Wolfram/Applications/FeynCalc",
            "entrypoint": "/long/path/.Wolfram/Applications/FeynCalc/Kernel/init.m",
            "load_hint": 'Needs["FeynCalc`"]',
            "bootstrap_var": None,
            "children": [],
        },
        {
            "kind": "collection",
            "name": "xAct",
            "context": None,
            "path": "/long/path/.Wolfram/Applications/xAct",
            "entrypoint": None,
            "load_hint": None,
            "bootstrap_var": None,
            "children": [
                {"name": "xTensor", "load_hint": 'Needs["xAct`xTensor`"]', "path": "/.../xTensor", "entrypoint": "/.../init.m", "context": "xAct`xTensor`"},
            ],
        },
    ]
    rendered = format_list_wolfram_libraries(raw)
    # The loadable context — what the agent must pass to libraries=[...] — must be
    # the prominent identifier on each line.
    assert '"FeynCalc`"' in rendered
    assert '"xAct`xTensor`"' in rendered
    # Display names still present for human readability.
    assert "FeynCalc" in rendered
    assert "xTensor" in rendered
    # Collection should be marked as non-loadable so the agent doesn't pass "xAct`".
    assert "[collection" in rendered
    assert "/long/path/.Wolfram" not in rendered  # absolute paths should not echo
    assert "Kernel/init.m" not in rendered  # internal entrypoint paths neither


# --------------------------------------------------------------------------- #
# Compute render: warning-class verdict, kernel identity, clamp notice         #
# --------------------------------------------------------------------------- #


def _compute(**over) -> dict:
    payload = {
        "output": "{{theta -> ArcSin[v/c]}}",
        "output_form": "plain",
        "success": True,
        "warnings": [],
        "duration_ms": 173,
        "notes": [],
        "kernel": None,
        "kernel_route": None,
    }
    payload.update(over)
    return payload


def test_a_success_with_kernel_messages_leads_with_the_warning_headline() -> None:
    """The papercut: NMaximize returned unevaluated under a run of load-failure
    messages and reported ``success=True``, so the symbolic junk flowed
    downstream. ``success`` stays boolean — the render is what stops reading as
    a plain success."""
    rendered = format_evaluate_wolfram(
        _compute(
            warnings=[
                "IPOPTMinimize::varsnone: No variables were given.",
                "Experimental`CreateNumericalFunction::optrs: Invalid option.",
            ]
        )
    )

    first = rendered.splitlines()[0]
    assert first == (
        "Completed with kernel messages — the result may be unevaluated or "
        "degraded; inspect before use: ::varsnone, ::optrs."
    )
    # The body still renders in full beneath it.
    assert "Output (plain):" in rendered
    assert "IPOPTMinimize::varsnone: No variables were given." in rendered


def test_the_headline_counts_the_messages_it_does_not_name() -> None:
    rendered = format_evaluate_wolfram(
        _compute(
            warnings=[
                "A::one: first.",
                "B::two: second.",
                "C::three: third.",
                "D::four: fourth.",
            ]
        )
    )

    assert rendered.splitlines()[0].endswith("::one, ::two (+2 more).")


def test_a_message_without_a_tag_is_named_by_its_own_label() -> None:
    """No demote-list is maintained, so every message class reaches the headline
    — including a package's info banner, which names itself before a colon
    rather than with a ``::`` tag."""
    rendered = format_evaluate_wolfram(
        _compute(warnings=["** DefManifold: Defining manifold M4."])
    )

    assert rendered.splitlines()[0].endswith("inspect before use: ** DefManifold.")


def test_a_clean_success_keeps_the_plain_header() -> None:
    rendered = format_evaluate_wolfram(_compute())

    assert rendered.splitlines()[0] == "Output (plain):"
    assert "kernel messages" not in rendered


def test_a_failure_with_messages_keeps_the_failure_header() -> None:
    """The headline is a success-only qualifier: a failure already says the run
    did not produce a usable result."""
    rendered = format_evaluate_wolfram(
        _compute(success=False, output="", error="wolframscript timed out",
                 warnings=["Timed out after 60s (capabilities.mathematica.timeout_seconds)"])
    )

    assert rendered.splitlines()[0] == "Compute failed:"


def test_a_result_names_the_kernel_that_produced_it() -> None:
    rendered = format_run_wolfram_script(
        _compute(kernel="Wolfram 13.2.1", kernel_route="wolframscript -local, auto mode")
    )

    assert "Kernel: Wolfram 13.2.1 (wolframscript -local, auto mode)." in rendered


def test_a_kernel_with_no_observed_version_still_names_its_route() -> None:
    rendered = format_evaluate_wolfram(
        _compute(kernel="Wolfram", kernel_route="wolframscript, binary mode")
    )

    assert "Kernel: Wolfram (wolframscript, binary mode)." in rendered


def test_a_call_that_reached_no_kernel_carries_no_kernel_line() -> None:
    rendered = format_evaluate_wolfram(
        _compute(success=False, output="", error="Script not found: notes.txt")
    )

    assert "Kernel:" not in rendered


def test_the_clamp_notice_renders_beside_the_result() -> None:
    """A timeout clamp is an operational notice, not a kernel diagnostic, so it
    renders as its own line and does not raise the warning-class headline."""
    rendered = format_evaluate_wolfram(
        _compute(
            notes=[
                "Note: requested timeout 300 s exceeds the system ceiling; 60 s "
                "applied (`capabilities.mathematica.timeout_seconds` — the user "
                "can raise or clear it in Settings → Capabilities)."
            ]
        )
    )

    assert rendered.splitlines()[0] == "Output (plain):"
    assert "exceeds the system ceiling" in rendered


def test_a_message_with_neither_a_tag_nor_a_label_is_named_by_its_head() -> None:
    """The last fallback. A kernel message that carries no ``::`` tag and no
    label before a colon still has to name itself in the headline, or the
    warning class would announce a list of nothing."""
    rendered = format_evaluate_wolfram(
        _compute(warnings=["numerical instability detected"])
    )

    assert rendered.splitlines()[0].endswith(
        "inspect before use: numerical instability detected."
    )


def test_a_long_tagless_message_is_cut_to_a_head_in_the_headline() -> None:
    """The headline is a glance line; the full text is in the warnings block
    below it, so a long message is elided under the house convention rather than
    pushing the headline off a screen."""
    rendered = format_evaluate_wolfram(
        _compute(warnings=["a" * 120])
    )

    headline = rendered.splitlines()[0]
    assert "(+" in headline and "chars)" in headline
    assert len(headline) < 160
