"""Promises the live tool descriptions make to the agent reading them.

A tool description is the only place an agent learns a rule before it hits one,
so the load-bearing sentences are pinned here against the built registry rather
than against the module source: the description the server ships is the one
under test.
"""

from __future__ import annotations

import pytest

from openphysics.mcp.server import build_registry


@pytest.fixture(scope="module")
def descriptions() -> dict[str, str]:
    return {
        tool_id: metadata.description
        for tool_id, (metadata, _handler) in build_registry().items()
    }


def test_store_node_names_the_verified_gate_and_the_proposal_route(
    descriptions: dict[str, str],
) -> None:
    """The wall was discoverable only by hitting it, and the refusal was then
    the first place a caller met the rule."""
    assert (
        "A verified node is read-only to agents unless the project allows "
        "agent node edits, or the node is flagged and flag repair mode is on; "
        "otherwise use graph.propose_node_edit."
    ) in descriptions["graph.store_node"]


def test_store_node_says_a_resolved_handle_records_one_more_product(
    descriptions: dict[str, str],
) -> None:
    """A repair's replacement names the resolved draft's handle; the
    description says what that write does to the Stage."""
    assert (
        "Finalize with graph.mark_draft_resolved. Naming the handle of a draft "
        "already resolved records the node as one more product of that Stage, "
        "a repair's replacement. Promoting into an existing node"
    ) in descriptions["graph.store_node"]


def test_delete_node_names_the_permission_and_the_verified_rule(
    descriptions: dict[str, str],
) -> None:
    """`repair=true` is a destructive rewrite of every dependent, and the
    deletion of a verified node the user's decision: both are gated on the
    autonomy leaf rather than on the repair scope. A lock refuses whatever the
    setting, and the way on is the user's unlock."""
    assert (
        "Delete a node. A node that other nodes declare as a dependency needs "
        "repair=true: each loses that dependency, the graph nodes among them "
        "lose their review pass and receive an own flag if they lack one. "
        "Nodes directly below them also lose their review pass. Verified nodes "
        "at or below them return to provisional. Without repair=true the refusal "
        "names the dependents. repair=true, and the deletion of a "
        "verified node, require the project to allow agent node edits "
        "(workflow.auto_node_edits). A locked node is not deleted, and neither "
        "is a node that a locked node depends on: the user unlocks the locked "
        "node first."
    ) in descriptions["graph.delete_node"]


@pytest.mark.parametrize(
    "tool_id",
    ["target.complete", "target.accept_incomplete", "target.resume", "target.accept_blocked"],
)
def test_the_lifecycle_tools_name_the_setting_they_need(
    descriptions: dict[str, str], tool_id: str
) -> None:
    """Each of the four commits a decision that is the user's unless the
    effective `workflow.auto_target` delegates it; with the setting on the
    decision is the agent's own, so none holds it to the user's stated word."""
    description = " ".join(descriptions[tool_id].split())
    assert (
        "Available only while the effective ``workflow.auto_target`` setting is on; "
        "otherwise "
    ) in description
    assert "actually made" not in description
    assert "Commit the user's decision" not in description


def test_target_complete_names_the_tools_that_check_a_closing_report(
    descriptions: dict[str, str],
) -> None:
    """Under the setting `target.complete` has the reach of Mark completed and
    runs no completion gate; the two acceptances are the guarded tools."""
    assert (
        "The tool checks no condition of completion: where the closing report is "
        "incomplete or blocked, `target.accept_incomplete` and `target.accept_blocked` "
        "are the tools that do."
    ) in descriptions["target.complete"]


@pytest.mark.parametrize(
    "tool_id",
    ["comm.get_brief", "graph.get_prenode", "graph.get_my_prenodes"],
)
def test_the_judgment_reads_promise_only_the_current_revision(
    descriptions: dict[str, str], tool_id: str
) -> None:
    """Judgment reads are scoped to the target's current revision so they can
    never disagree with the APPROVED derivation, and an edit-driven revision
    bump supersedes the prior loop's judgments. An unqualified "the latest
    verdict" reads as a promise the code correctly does not keep."""
    assert "of the current target-revision" in descriptions[tool_id]
