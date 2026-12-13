from __future__ import annotations

from openphysics.skills import DASHBOARD_SUBSCRIPTION_PROFILE, load_builtin_source_library
from openphysics.skills.state_subscriptions import get_operational_state_subscription_catalog


# The former unconditional get_status top-level blocks, now subscriptions. The
# DASHBOARD profile (the daemon role-agnostic path) must carry exactly these so
# its payload stays unchanged; pinned below so adding a curated block without
# adding it to the profile (or vice versa) fails.
CURATED_BLOCK_IDS = {
    "project_description",
    "pokes",
    "recent_blockers",
    "recent_incomplete_warnings",
    "dispatch_state",
    "prenode_state",
    "recent_sessions",
    "recent_delegation_events",
    "state_revision_snapshot",
    "delta_since_baseline",
    "caller_needs_full_snapshot",
}


EXPECTED_SUBSCRIPTION_IDS = {
    "project_guidance",
    "target_state",
    "prenode_queue_summary",
    "prenode_queue",
    "verification_frontier_summary",
    "review_blockers_summary",
    "flagged_summary",
    "flagged",
    "readiness_summary",
    "readiness",
    "recent_changes_summary",
    "cluster_graph_summary",
    "staff_roster",
    # Smart-stat curated blocks (formerly unconditional get_status fields).
    "project_description",
    "conventions",
    "pokes",
    "recent_blockers",
    "recent_incomplete_warnings",
    "dependency_cycles",
    "dispatch_state",
    "prenode_state",
    "recent_sessions",
    "recent_delegation_events",
    "state_revision_snapshot",
    "delta_since_baseline",
    "caller_needs_full_snapshot",
    # Serve-cursor blocks (get-status-overhaul-v2 §3 / §7 / §9).
    "relay_handoff",
    "workflow_knobs",
    "settings_delta",
    "composition_state",
    "system_use",
}

# Project-wide subscriptions take no scope inputs (they ignore role/targets/scope).
UNSCOPED_SUBSCRIPTION_IDS = {
    "staff_roster",
    "system_use",
    "cluster_graph_summary",
    "project_description",
    "conventions",
    "pokes",
    "recent_blockers",
    "recent_incomplete_warnings",
    "dependency_cycles",
    "prenode_state",
    "recent_sessions",
    "recent_delegation_events",
    "state_revision_snapshot",
    "workflow_knobs",
}


def test_operational_state_subscription_catalog_has_accepted_initial_ids() -> None:
    catalog = get_operational_state_subscription_catalog()

    assert set(catalog) == EXPECTED_SUBSCRIPTION_IDS
    assert "work_plan" not in catalog
    assert "workplan" not in catalog


def test_dashboard_profile_is_exactly_the_curated_block_set() -> None:
    # The daemon role-agnostic path resolves DASHBOARD_SUBSCRIPTION_PROFILE; it must
    # equal the curated-block set (and every id must be a real catalog entry), so a
    # block added to one but not the other can never silently drop from the daemon
    # payload.
    catalog = get_operational_state_subscription_catalog()
    assert set(DASHBOARD_SUBSCRIPTION_PROFILE) == CURATED_BLOCK_IDS
    assert CURATED_BLOCK_IDS <= set(catalog)
    # No duplicates in the profile tuple.
    assert len(DASHBOARD_SUBSCRIPTION_PROFILE) == len(set(DASHBOARD_SUBSCRIPTION_PROFILE))


def test_operational_state_subscription_catalog_entries_have_required_metadata() -> None:
    catalog = get_operational_state_subscription_catalog()

    for subscription_id, subscription in catalog.items():
        assert subscription.subscription_id == subscription_id
        assert subscription.purpose
        assert subscription.producer.startswith("serve.")
        if subscription_id not in UNSCOPED_SUBSCRIPTION_IDS:
            assert subscription.scope_inputs
        assert subscription.availability
        assert subscription.output_budget > 0
        assert subscription.formatter


def test_subagents_subscribe_to_the_conventions_and_the_mains_to_the_project() -> None:
    # A subagent's brief carries the conventions and not the research question;
    # each main keeps the project description for its first turn.
    library = load_builtin_source_library()
    roles = {meta.role_id: meta for meta in library.list_role_metadata()}
    mains = {role_id for role_id, meta in roles.items() if meta.must_be_main}
    assert mains == {"orchestrator", "assistant"}
    subagents = set(roles) - mains
    assert len(subagents) == 14
    for role_id in sorted(subagents):
        subscriptions = roles[role_id].startup_state_subscription
        assert "state_subscription.conventions" in subscriptions, role_id
        assert "state_subscription.project_description" not in subscriptions, role_id
    for role_id in sorted(mains):
        subscriptions = roles[role_id].startup_state_subscription
        assert "state_subscription.project_description" in subscriptions, role_id
        assert "state_subscription.conventions" not in subscriptions, role_id
