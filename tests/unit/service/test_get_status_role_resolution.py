"""Role-set-driven ``workflow.get_status`` subscription resolution (#20/#58).

The agent passes ``role_set`` — its running staff member's role-set key (the
token printed in its bundle) — and the delivered ``subscriptions`` are that
staff member's persisted operational-state union. Resolution matches the key
against ``bundle_subscriptions`` (no re-parsing). Split-AO resolves a single
role's key to its own bundle; joint-AO resolves the merged key to the union. A
key matching no composed staff member yields a warning, split by remedy: a key
no manifest ever composed is a caller-side miss, so the warning names the
composed roster; a historically composed key rides a wind-down thread, so the
fact stands alone.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import UnresolvedRoleSetKey
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _backend(project_root: Path, *, mode: str = "split-AO") -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root)
    config = backend.store.load_config()
    # The AO shape is the staffing, not a stored mode: split-AO = two main
    # members, joint-AO = one merged main member (the default). Construct the
    # main slot(s) explicitly so each test controls subagents via
    # `_staff_subagent`, independent of the seed roster's default shape.
    if mode == "joint-AO":
        config["staff"] = [
            {
                "uid": "main-merged",
                "slot": "main",
                "enabled": True,
                "roles": ["assistant", "orchestrator"],
                "model": None,
                "effort": None,
            }
        ]
    else:
        config["staff"] = [
            {
                "uid": f"main-{role}",
                "slot": "main",
                "enabled": True,
                "roles": [role],
                "model": None,
                "effort": None,
            }
            for role in ("orchestrator", "assistant")
        ]
    backend.store.save_config(config)
    return backend


def test_no_manifest_returns_actionable_warning(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    # No compose_skills() call → no manifest persisted yet.
    status = backend.get_workflow_status(role_set="orchestrator")
    assert status["subscriptions"] == {}
    assert any("No provider artifact manifest" in w for w in status["warnings"])


def test_empty_key_warns_rather_than_degrading_silently(tmp_path: Path) -> None:
    # An explicit "" is an agent mistake (it should pass its key), distinct from
    # role_set=None (the role-agnostic dashboard/extension path).
    backend = _backend(tmp_path)
    backend.compose_skills()

    empty = backend.get_workflow_status(role_set="")
    assert empty["subscriptions"] == {}
    assert any("role-set key" in w for w in empty["warnings"])

    # role_set=None stays the silent role-agnostic path (no warning); it resolves
    # the DASHBOARD profile rather than an empty set.
    agnostic = backend.get_workflow_status()
    assert agnostic["subscriptions"]  # the DASHBOARD profile, not empty
    assert not any("role-set key" in w for w in agnostic["warnings"])


def test_split_ao_single_role_resolves_to_own_bundle(tmp_path: Path) -> None:
    backend = _backend(tmp_path, mode="split-AO")
    backend.compose_skills()

    orch = backend.get_workflow_status(role_set="orchestrator")
    # Orchestrator's declared set (broad operational state). It takes the full
    # form `flagged` (not `flagged_summary`): with no graph-read tool it cannot
    # drill down, so its dispatch-gate flag view must carry the whole list.
    assert "prenode_queue_summary" in orch["subscriptions"]
    assert "flagged" in orch["subscriptions"]
    assert "flagged_summary" not in orch["subscriptions"]
    assert not any("role-set key" in w for w in orch["warnings"])

    assistant = backend.get_workflow_status(role_set="assistant")
    # Assistant's narrower declared set — and NOT the orchestrator's extras.
    assert "review_blockers_summary" in assistant["subscriptions"]
    assert "prenode_queue_summary" not in assistant["subscriptions"]


def test_analyst_and_assistant_get_no_prenode_state(tmp_path: Path) -> None:
    """The prenode-access denial (#48/#51), end-to-end: neither the Analyst nor the
    Assistant receives the `prenode_state` subscription (nor `prenode_queue_summary`);
    the Orchestrator dispatch gate keeps both. This is the headline deliverable —
    the meeting decided neither planning/main role sees prenode data."""
    backend = _backend(tmp_path, mode="split-AO")
    # Staff an Analyst so its bundle composes and resolves.
    config = backend.store.load_config()
    config["staff"].append(
        {"uid": "sub-analyst", "slot": "subagent", "enabled": True,
         "roles": ["analyst"], "model": None, "effort": None}
    )
    backend.store.save_config(config)
    backend.compose_skills()

    for role in ("analyst", "assistant"):
        subs = backend.get_workflow_status(role_set=role)["subscriptions"]
        assert "prenode_state" not in subs, f"{role} must not receive prenode_state"
        assert "prenode_queue_summary" not in subs, f"{role} must not receive prenode_queue_summary"

    orch = backend.get_workflow_status(role_set="orchestrator")["subscriptions"]
    assert "prenode_state" in orch
    assert "prenode_queue_summary" in orch

    # The denial holds on the startup-brief path too: the Analyst is a subagent
    # dispatched with a brief, and its bundle is the same resolved subscription set.
    analyst_brief = backend.get_startup_brief("analyst")["subscriptions"]
    assert "prenode_state" not in analyst_brief
    assert "prenode_queue_summary" not in analyst_brief


def test_joint_ao_merged_key_resolves_to_union(tmp_path: Path) -> None:
    backend = _backend(tmp_path, mode="joint-AO")
    backend.compose_skills()

    # The merged staff-member key resolves to the union of both roles' subscriptions.
    # The key is display_order-sorted (orchestrator before assistant).
    status = backend.get_workflow_status(role_set="orchestrator--assistant")
    assert "prenode_queue_summary" in status["subscriptions"]  # orchestrator's
    assert "review_blockers_summary" in status["subscriptions"]  # both
    assert not any("role-set key" in w for w in status["warnings"])


def test_unmatched_key_yields_actionable_error(tmp_path: Path) -> None:
    backend = _backend(tmp_path, mode="split-AO")
    backend.compose_skills()

    # 'curator' is not staffed; and under split-AO there is no merged main bundle.
    status = backend.get_workflow_status(role_set="curator")
    assert status["subscriptions"] == {}
    (warning,) = [w for w in status["warnings"] if "role-set key" in w]
    # A key no manifest ever composed is a caller-side miss (entry prompt
    # passing an elementary role name, a typo): the roster is the actionable
    # fact. Only a *historically* composed key rides wind-down serves, where
    # the roster stays off (see the removed-key test below).
    assert "curator" in warning
    assert "Composed keys" in warning
    assert "'assistant'" in warning and "'orchestrator'" in warning
    assert (
        "If you have not been assigned a role by the user, stop immediately "
        "and ask." in warning
    )

    # Split-AO: the merged key does NOT match (no merged bundle exists) and
    # was never composed under this staffing — roster again.
    merged = backend.get_workflow_status(role_set="orchestrator--assistant")
    assert merged["subscriptions"] == {}
    assert any("Composed keys" in w for w in merged["warnings"])


def test_roster_names_main_slot_keys_only(tmp_path: Path) -> None:
    """Only a main agent can arrive holding a key nothing composed — a subagent
    never picks its own key. So the roster enumerates the main-slot staff members
    (``must_be_main`` roles) and leaves the subagents out: offering a Curator's
    key invites the caller to re-key itself as a subagent it is not."""
    backend = _backend(tmp_path, mode="split-AO")
    config = backend.store.load_config()
    config["staff"].extend(
        [
            {"uid": "sub-curator", "slot": "subagent", "enabled": True,
             "roles": ["curator"], "model": None, "effort": None},
            {"uid": "sub-calculator", "slot": "subagent", "enabled": True,
             "roles": ["calculator"], "model": None, "effort": None},
        ]
    )
    backend.store.save_config(config)
    backend.compose_skills()

    # The subagent keys really are composed (they resolve as dispatch targets)…
    assert backend.get_workflow_status(role_set="curator")["subscriptions"]

    (warning,) = [
        w
        for w in backend.get_workflow_status(role_set="typo-key")["warnings"]
        if "role-set key" in w
    ]
    # …and none of them appears in the roster the misfiring main agent is handed.
    assert "'orchestrator'" in warning and "'assistant'" in warning
    assert "'curator'" not in warning
    assert "'calculator'" not in warning
    assert "'calculator-critic'" not in warning


def test_joint_ao_roster_names_the_merged_main_key(tmp_path: Path) -> None:
    """The main slot is read off the manifest entry's roles, not a hardcoded name:
    under joint-AO the one main bundle is the merged key."""
    backend = _backend(tmp_path, mode="joint-AO")
    config = backend.store.load_config()
    config["staff"].append(
        {"uid": "sub-curator", "slot": "subagent", "enabled": True,
         "roles": ["curator"], "model": None, "effort": None}
    )
    backend.store.save_config(config)
    backend.compose_skills()

    (warning,) = [
        w
        for w in backend.get_workflow_status(role_set="typo-key")["warnings"]
        if "role-set key" in w
    ]
    assert "Composed keys: 'orchestrator--assistant'." in warning


def test_full_on_unresolved_key_says_it_has_no_effect(tmp_path: Path) -> None:
    backend = _backend(tmp_path, mode="split-AO")
    backend.compose_skills()

    status = backend.get_workflow_status(role_set="curator", full=True)
    assert any(
        "full=true has no effect" in w for w in status["warnings"]
    )
    # Without full, the note stays off.
    plain = backend.get_workflow_status(role_set="curator")
    assert not any("full=true" in w for w in plain["warnings"])


def test_removed_role_set_key_warns_without_roster(tmp_path: Path) -> None:
    # Compose the merged main once, then restaff to split-AO and recompose:
    # `orchestrator--assistant` leaves the composition but stays historically
    # composed — the wind-down shape, where the roster would invite a stopped
    # thread to re-key itself.
    backend = _backend(tmp_path, mode="joint-AO")
    backend.compose_skills()
    config = backend.store.load_config()
    config["staff"] = [
        {
            "uid": f"main-{role}",
            "slot": "main",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for role in ("orchestrator", "assistant")
    ]
    backend.store.save_config(config)
    backend.compose_skills()

    status = backend.get_workflow_status(role_set="orchestrator--assistant")
    assert status["subscriptions"] == {}
    (warning,) = [w for w in status["warnings"] if "role-set key" in w]
    assert "orchestrator--assistant" in warning
    assert "Composed keys" not in warning


def test_no_roles_is_role_agnostic_dashboard(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    backend.compose_skills()
    # The human/extension dashboard surface resolves the DASHBOARD profile: every
    # curated block arrives as a subscription (no separate top-level fields).
    status = backend.get_workflow_status()
    subs = status["subscriptions"]
    assert "pokes" in subs
    assert "recent_blockers" in subs
    assert "prenode_state" in subs


def _scoped_readiness(backend: BackendService, role_set: str) -> dict:
    return backend._produce_subscription(
        "readiness_summary",
        role=role_set,
        targets=[],
        scope=None,
        capability_scope=backend._resolve_role_set_subscriptions(role_set)[
            "capability_scope"
        ],
    )


def _readiness_check_ids(backend: BackendService, role_set: str) -> set[str]:
    """Every row the scope filter kept, not only the ones carrying an issue.

    ``readiness`` is the full form of the same producer behind
    ``readiness_summary`` and runs the same capability-scope filter, so it shows
    the rows a host with nothing missing would leave issue-free.
    """
    full = backend._produce_subscription(
        "readiness",
        role=role_set,
        targets=[],
        scope=None,
        capability_scope=backend._resolve_role_set_subscriptions(role_set)[
            "capability_scope"
        ],
    )
    return {check["id"] for check in full["data"]["checks"]}


def test_readiness_summary_scoped_to_subagent_capabilities(tmp_path: Path) -> None:
    # A dispatched subagent reads only the readiness checks for the capabilities
    # its role-set wields (#42): a Calculator sees its capability checks and NOT
    # the user/daemon-owned project/skills/provider/mcp rows. ``check_count`` is
    # every row the producer considered, so it proves the scope filter ran
    # regardless of which rows are ready/non-ready.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()

    scoped = _scoped_readiness(backend, "calculator")
    unscoped = backend._produce_subscription(
        "readiness_summary", role="orchestrator", targets=[], scope=None
    )
    unscoped_full = backend._produce_subscription(
        "readiness", role="orchestrator", targets=[], scope=None
    )
    # The subagent considers strictly fewer checks than the whole-project envelope.
    assert scoped["data"]["check_count"] < unscoped["data"]["check_count"]
    # The scoped envelope is exactly the wielded capabilities' rows: no
    # project/skills/provider/mcp row leaks in, and none of the role-set's own
    # rows is stripped. Asserted over every kept row rather than the issue rows,
    # since which rows carry an issue is a property of the host's toolchain.
    #
    # The wielded set is read from the same resolver the production filter uses
    # rather than restated, so it tracks the role file's ``capability_skills``
    # (git rides in as `^git`).
    wielded, is_main = backend._role_set_capability_scope(["calculator"])
    assert not is_main and wielded  # a scoped subagent, not the unscoped main gate
    scoped_ids = _readiness_check_ids(backend, "calculator")
    unscoped_ids = {check["id"] for check in unscoped_full["data"]["checks"]}
    assert scoped_ids == {
        check_id
        for check_id in unscoped_ids
        if any(check_id.startswith(f"capability_{cap}_") for cap in wielded)
    }
    assert scoped_ids  # a filter that kept nothing would satisfy the equality


def test_readiness_summary_unscoped_for_main_agent(tmp_path: Path) -> None:
    # The Orchestrator is the whole-project dispatch gate: its scope resolves to
    # is_main → the unscoped envelope (it must see project/skills/provider + the
    # literature reachability rows it gates Scout dispatch on). Proven by check
    # parity with the role-agnostic extension path.
    backend = _backend(tmp_path)
    backend.compose_skills()

    _capability_ids, is_main = backend._resolve_role_set_subscriptions(
        "orchestrator"
    )["capability_scope"]
    assert is_main is True

    # The Orchestrator subscribes to the full `readiness` id (#73), not the
    # summary; both forms carry check_count in their data.
    orch = backend.get_workflow_status(role_set="orchestrator")
    main_count = orch["subscriptions"]["readiness"]["data"]["check_count"]
    agnostic = backend._produce_subscription(
        "readiness_summary", role="orchestrator", targets=[], scope=None
    )
    assert main_count == agnostic["data"]["check_count"]


def test_readiness_summary_unscoped_on_extension_path(tmp_path: Path) -> None:
    # The role-agnostic extension full-refresh passes no capability_scope →
    # unscoped full envelope (separate code path from role subscriptions). It must
    # consider more checks than any single subagent's scoped view.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    sub = backend._produce_subscription(
        "readiness_summary", role="orchestrator", targets=[], scope=None
    )
    scoped = _scoped_readiness(backend, "calculator")
    assert sub["data"]["check_count"] > scoped["data"]["check_count"]


def test_flagged_full_form_uncapped_summary_form_capped(tmp_path: Path) -> None:
    # The full-form `flagged` and summary-form `flagged_summary` share one producer
    # (`_subscription_flagged`); the requested id selects the form. With more flagged
    # nodes than the display cap, `flagged` returns ALL of them (uncapped — the
    # graph-tool-free Orchestrator dispatch gate has no drill-down) while
    # `flagged_summary` truncates to the cap. Both report the same total.
    backend = _backend(tmp_path)
    cap = backend._summary_caps().get("flagged_display_cap", 10)
    n = cap + 2
    for i in range(n):
        label = f"FN{i:02d}"
        backend.store.store_node(
            label=label, description="d", content=r"\x", status="provisional",
            variables_introduced=[], variables_used=[], assumptions=[],
        )
        backend.store.flag_node(label=label, reason="needs check")

    full = backend._produce_subscription("flagged", role="orchestrator", targets=[], scope=None)
    summary = backend._produce_subscription("flagged_summary", role="orchestrator", targets=[], scope=None)

    assert full["subscription_id"] == "flagged"
    assert summary["subscription_id"] == "flagged_summary"
    # Full form carries every flagged node; summary form caps the list.
    assert len(full["data"]["scoped_flagged"]) == n
    assert len(summary["data"]["scoped_flagged"]) == cap
    # Both report the same true total.
    assert full["data"]["total_flagged"] == n
    assert summary["data"]["total_flagged"] == n


def test_readiness_full_form_carries_every_check_summary_form_issues_only(tmp_path: Path) -> None:
    # The full-form `readiness` and summary-form `readiness_summary` share one
    # producer (#73): the full form ships every check (the dispatch-gate
    # Orchestrator reads the whole envelope), the summary ships the issue rows.
    # Both carry check_count.
    backend = _backend(tmp_path)
    backend.compose_skills()
    full = backend._produce_subscription("readiness", role="orchestrator", targets=[], scope=None)
    summary = backend._produce_subscription("readiness_summary", role="orchestrator", targets=[], scope=None)

    assert full["subscription_id"] == "readiness"
    assert summary["subscription_id"] == "readiness_summary"
    # Full form lists every check; summary form lists issues (not-ready) only.
    assert full["data"]["check_count"] == summary["data"]["check_count"]
    assert len(full["data"]["checks"]) == full["data"]["check_count"]
    assert "checks" not in summary["data"]
    assert full["data"]["issue_count"] == len(summary["data"]["issues"])


def test_prenode_queue_full_form_uncapped_summary_form_capped(tmp_path: Path) -> None:
    # The full-form `prenode_queue` (Curator) and summary-form
    # `prenode_queue_summary` (Orchestrator) share one producer (#73); the id
    # selects the form. With more ready drafts than the display cap, the full
    # form returns ALL of them while the summary truncates. Both report the same
    # counts.
    backend = _backend(tmp_path)
    cap = backend._summary_caps().get("prenode_queue_display_cap", 25)
    n = cap + 2
    for i in range(n):
        backend.store.store_prenode(label_stem=f"PQ{i:03d}", description="d", content=r"\x")

    full = backend._produce_subscription("prenode_queue", role="curator", targets=[], scope=None)
    summary = backend._produce_subscription("prenode_queue_summary", role="orchestrator", targets=[], scope=None)

    assert full["subscription_id"] == "prenode_queue"
    assert summary["subscription_id"] == "prenode_queue_summary"
    # Full form carries every ready draft; summary form caps the list.
    assert len(full["data"]["ready"]) == n
    assert len(summary["data"]["ready"]) == cap
    # Both report the same true counts.
    assert full["data"]["counts"]["ready"] == n
    assert summary["data"]["counts"]["ready"] == n


def _staff_subagent(backend: BackendService, uid: str, roles: list[str], **extra) -> None:
    config = backend.store.load_config()
    config["staff"] = list(config.get("staff") or []) + [
        {"uid": uid, "slot": "subagent", "enabled": True, "roles": roles, **extra}
    ]
    backend.store.save_config(config)


def test_staff_roster_lists_dispatchable_members_with_keys_and_kind(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    _staff_subagent(backend, "a", ["calculator", "coder"], model="claude-opus-4-8", effort="high")
    _staff_subagent(backend, "s", ["scout"])
    backend.compose_skills()

    roster = backend._subscription_staff_roster()
    assert roster["status"] == "available"
    by_key = {m["key"]: m for m in roster["data"]["staff"]}

    # Main-thread bundles (orchestrator / assistant) are excluded — not dispatch targets.
    assert "orchestrator" not in by_key and "assistant" not in by_key

    # Composed author: its canonical key, author kind, model/effort joined, per-role summaries.
    author = by_key["calculator--coder"]
    assert author["kind"] == "author"
    assert (author["model"], author["effort"]) == ("claude-opus-4-8", "high")
    assert [r["role"] for r in author["roles"]] == ["calculator", "coder"]
    assert all(r["delegation_summary"] for r in author["roles"])

    # The induced critic appears with its composed key, marked critic.
    assert by_key["calculator-critic--coder-critic"]["kind"] == "critic"

    # Single-role non-adversary author appears too; no critic induced for it.
    assert by_key["scout"]["kind"] == "author"

    # The actionable keys ride the summary line (the surface the agent reads).
    assert "calculator--coder" in roster["summary"]
    assert "calculator-critic--coder-critic" in roster["summary"]


def test_staff_roster_degraded_without_manifest(tmp_path: Path) -> None:
    backend = _backend(tmp_path)  # no compose_skills() → no manifest
    roster = backend._subscription_staff_roster()
    assert roster["status"] == "degraded"
    assert roster["data"] == {}


def test_staff_roster_model_effort_is_exact_per_member(tmp_path: Path) -> None:
    # Subset-related role sets are legal (Rule 3 forbids only identical sets).
    # Each member's model/effort must come from its OWN config row — an exact
    # match, not a superset match that would attach the composed member's.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "super", ["calculator", "coder"], model="m-super", effort="high")
    _staff_subagent(backend, "sub", ["calculator"], model="m-sub", effort="low")
    backend.compose_skills()

    by_key = {m["key"]: m for m in backend._subscription_staff_roster()["data"]["staff"]}
    assert (by_key["calculator"]["model"], by_key["calculator"]["effort"]) == ("m-sub", "low")
    assert (by_key["calculator--coder"]["model"], by_key["calculator--coder"]["effort"]) == ("m-super", "high")


def _main_entry() -> dict:
    return {"uid": "main", "slot": "main", "enabled": True, "roles": ["assistant", "orchestrator"]}


def test_preview_critic_induction_returns_induced_for_draft(tmp_path: Path) -> None:
    backend = _backend(tmp_path)  # no persistence needed — preview is pure
    draft = [
        _main_entry(),
        {"uid": "a", "slot": "subagent", "enabled": True, "roles": ["calculator", "coder"], "model": "m1"},
        {"uid": "s", "slot": "subagent", "enabled": True, "roles": ["scout"]},
    ]
    result = backend.preview_critic_induction(draft)
    assert result["errors"] == []
    induced = {c["key"]: c for c in result["induced_critics"]}
    # Composed author induces its composed critic; the non-adversary author induces none.
    assert set(induced) == {"calculator-critic--coder-critic"}
    assert induced["calculator-critic--coder-critic"]["roles"] == ["calculator-critic", "coder-critic"]


def test_preview_critic_induction_surfaces_user_staffed_critic_error(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    draft = [_main_entry(), {"uid": "x", "slot": "subagent", "enabled": True, "roles": ["calculator-critic"]}]
    result = backend.preview_critic_induction(draft)
    assert result["induced_critics"] == []
    assert any(e["code"] == "user_authored_critic_staff" for e in result["errors"])


def test_preview_critic_induction_classifies_by_reviews_not_uid(tmp_path: Path) -> None:
    # An author uid with surrounding whitespace must not surface the author as an
    # induced critic: induced members are identified by being Critics (reviews),
    # not by uid comparison against the draft (build_staff_plan strips uids).
    backend = _backend(tmp_path)
    draft = [_main_entry(), {"uid": "a ", "slot": "subagent", "enabled": True, "roles": ["calculator"]}]
    result = backend.preview_critic_induction(draft)
    keys = {c["key"] for c in result["induced_critics"]}
    assert keys == {"calculator-critic"}  # only the genuine induced critic, not the author


# --------------------------------------------------------------------------- #
# #60: reviews-grounded author/critic classification.                         #
# --------------------------------------------------------------------------- #


def test_roles_for_role_set_key_resolves_against_manifest(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    # An author key and its induced critic key both resolve to their roles.
    assert backend._roles_for_role_set_key("calculator") == ["calculator"]
    assert backend._roles_for_role_set_key("calculator-critic") == ["calculator-critic"]


def test_role_set_is_critic_grounded_in_reviews(tmp_path: Path) -> None:
    # The induced critic role declares ``reviews`` → critic; the author does not.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    assert backend._role_set_is_critic("calculator-critic") is True
    assert backend._role_set_is_critic("calculator") is False


def test_role_set_is_critic_composed_critic_is_critic(tmp_path: Path) -> None:
    # A composed critic role-set (every member declares reviews) is a critic.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "cc", ["calculator", "coder"])
    backend.compose_skills()
    assert backend._role_set_is_critic("calculator-critic--coder-critic") is True
    assert backend._role_set_is_critic("calculator--coder") is False


def test_role_set_is_main_orchestrator_split_ao(tmp_path: Path) -> None:
    # #71: the relay-write gate. Split-AO main is the bare ``orchestrator`` key —
    # a main-agent member carrying orchestrator. The sibling main key
    # ``assistant`` is main but carries no orchestrator (a relay is an
    # orchestration handoff), and a subagent key is not main.
    backend = _backend(tmp_path, mode="split-AO")
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    assert backend._role_set_is_main_orchestrator("orchestrator") is True
    assert backend._role_set_is_main_orchestrator("assistant") is False
    assert backend._role_set_is_main_orchestrator("calculator") is False


def test_role_set_is_main_orchestrator_joint_ao(tmp_path: Path) -> None:
    # #71: in joint-AO the merged main key ``orchestrator--assistant`` is a
    # main-agent member carrying orchestrator → may write a relay.
    backend = _backend(tmp_path, mode="joint-AO")
    backend.compose_skills()
    assert backend._role_set_is_main_orchestrator("orchestrator--assistant") is True


def test_role_set_is_main_split_ao(tmp_path: Path) -> None:
    # The relay-write gate: a key is main when any of its roles is declared
    # must_be_main, so both split-AO main keys qualify and a subagent does not.
    backend = _backend(tmp_path, mode="split-AO")
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    assert backend._role_set_is_main("orchestrator") is True
    assert backend._role_set_is_main("assistant") is True
    assert backend._role_set_is_main("calculator") is False


def test_role_set_is_main_joint_ao(tmp_path: Path) -> None:
    backend = _backend(tmp_path, mode="joint-AO")
    backend.compose_skills()
    assert backend._role_set_is_main("orchestrator--assistant") is True


def test_stale_key_resolves_against_an_older_retained_manifest(tmp_path: Path) -> None:
    # A role-set staffed in an earlier composition is restaffed away. Manifests
    # are append-only, so the prior key still resolves via the older manifest.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()  # manifest 1: calculator + induced calculator-critic
    # Restaff: drop the calculator, add a scout. New manifest has neither
    # calculator nor calculator-critic.
    config = backend.store.load_config()
    config["staff"] = [
        e for e in config["staff"] if "calculator" not in (e.get("roles") or [])
    ] + [{"uid": "s", "slot": "subagent", "enabled": True, "roles": ["scout"]}]
    backend.store.save_config(config)
    backend.compose_skills()  # manifest 2: scout only

    # The latest manifest no longer carries the calculator-critic key...
    assert "calculator-critic" not in backend.composed_role_set_keys()
    # ...but the older retained manifest does, so the stale key still resolves.
    assert backend._role_set_is_critic("calculator-critic") is True
    assert backend._roles_for_role_set_key("calculator") == ["calculator"]


def test_stale_key_resolves_after_many_recompositions(tmp_path: Path) -> None:
    # The manifest scan is unbounded (limit=-1), so a key resolves no matter how
    # many recompositions have happened since it was staffed — a valid key never
    # ages out of a fixed scan window. Regression guard: the author/critic check
    # must not raise on a live key just because the project recomposed many times.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()  # manifest 1 carries calculator + calculator-critic
    # Recompose many times (each writes a new append-only manifest) without
    # restaffing — far more than any small fixed window.
    for _ in range(30):
        backend.compose_skills()
    assert backend._role_set_is_critic("calculator-critic") is True
    assert backend._role_set_is_critic("calculator") is False


def test_unresolvable_key_raises(tmp_path: Path) -> None:
    # Both write-path role-set predicates resolve the key first, so an
    # unresolvable key propagates UnresolvedRoleSetKey rather than answering
    # False. The write tools gate on is_known_role_set_key first, so only a
    # resolvable key ever reaches these.
    backend = _backend(tmp_path)
    backend.compose_skills()  # only orchestrator/assistant staffed
    with pytest.raises(UnresolvedRoleSetKey):
        backend._role_set_is_critic("not-a-staffed-role-set")
    with pytest.raises(UnresolvedRoleSetKey):
        backend._role_set_is_main_orchestrator("not-a-staffed-role-set")
    with pytest.raises(UnresolvedRoleSetKey):
        backend._role_set_is_main("not-a-staffed-role-set")


def test_dispatch_state_drops_unresolvable_role_without_aborting(tmp_path: Path) -> None:
    # A read-only dashboard must not raise on a corrupt/stale historical role-set
    # key: it logs, surfaces a warning, and skips the row (loud but non-fatal).
    backend = _backend(tmp_path)
    _staff_subagent(backend, "c", ["calculator"])
    backend.compose_skills()
    target = backend.store.target_create(label="t", active=True)
    # A legitimate author report plus a corrupt historical role-set key that no
    # retained manifest resolves.
    backend.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=0, round=1,
        payload={"summary": "author r1"},
    )
    backend.store.upsert_communication(
        kind="report", role_set="ghost-role-set", target_id=target["id"],
        revision=0, round=1,
        payload={"summary": "corrupt historical row"},
    )

    status = backend.get_workflow_status()  # must not raise

    dispatch = status["subscriptions"]["dispatch_state"]
    entry = next(
        row for row in dispatch["data"]["dispatch_state"]
        if row["target_id"] == target["id"]
    )
    # The resolvable author row still counts; the corrupt key is skipped.
    assert entry["latest_author_round"] == 1
    # The dispatch warning now rides inside the dispatch_state subscription result.
    assert any("ghost-role-set" in w for w in dispatch["warnings"])


def _record_foreign_manifest(backend: BackendService) -> None:
    """A later manifest for a *different* harness, composing staff of its own."""
    backend.store.record_provider_artifact_manifest(
        provider="codex",
        provider_adapter_version="codex:0.1",
        staffing_snapshot=[{"model": "codex-model", "roles": ["analyst"]}],
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash="src",
        provider_inputs_hash="prov",
        stale_check_hash="stale",
        diagnostics=[],
        manifest={
            "composition": {
                "bundle_subscriptions": [
                    {
                        "key": "staff.analyst",
                        "roles": ["analyst"],
                        "state_subscriptions": [],
                        "composed_tool_ids": [],
                    }
                ]
            }
        },
    )


def test_composed_keys_ignore_a_foreign_providers_manifest(tmp_path: Path) -> None:
    # `_bundle_subscription_entries` means "the running composition", so it is
    # scoped to the configured provider. Unscoped it would take the newest
    # manifest overall — here a foreign harness's — and the configured
    # provider's own staff would vanish from every consumer that reads it.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "s", ["scout"])
    backend.compose_skills()
    assert "scout" in backend.composed_role_set_keys()

    _record_foreign_manifest(backend)

    assert "scout" in backend.composed_role_set_keys()
    assert "staff.analyst" not in backend.composed_role_set_keys()


def test_known_role_set_key_survives_a_foreign_providers_manifest(tmp_path: Path) -> None:
    # `is_known_role_set_key` is the write-path gate for `comm.write_brief`. An
    # unscoped read made a valid dispatch of the configured provider's own staff
    # rejectable the moment the project composed for a second harness.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "s", ["scout"])
    backend.compose_skills()

    _record_foreign_manifest(backend)

    assert backend.is_known_role_set_key("scout") is True
    assert backend.is_known_role_set_key("staff.analyst") is False


def test_write_brief_accepts_configured_staff_despite_a_foreign_manifest(tmp_path: Path) -> None:
    # End to end through the gate itself: the rejection named the foreign
    # harness's keys as the available ones, so the error actively misdirected.
    from openphysics.mcp import comm_tools

    backend = _backend(tmp_path)
    _staff_subagent(backend, "s", ["scout"])
    backend.compose_skills()

    _record_foreign_manifest(backend)

    written = comm_tools.write_brief(
        backend,
        role_set="scout",
        payload={
            "objective": "probe",
            "success_criteria": ["produce a result"],
            "failure_modes": ["DO NOT guess"],
        },
    )
    assert "scout" in written

    # The foreign harness's key is not dispatchable from this project.
    refused = comm_tools.write_brief(
        backend,
        role_set="staff.analyst",
        payload={
            "objective": "probe",
            "success_criteria": ["produce a result"],
            "failure_modes": ["DO NOT guess"],
        },
    )
    assert "comm.write_brief rejected" in refused
    assert "not a composed staff-member key" in refused


def test_staff_roster_ignores_a_foreign_providers_manifest(tmp_path: Path) -> None:
    # Both reads in `get_staff_roster` are scoped: the subscription entries that
    # produce the keys, and the staffing snapshot joined onto them for
    # model/effort. Unscoped, the roster listed the foreign harness's staff.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "s", ["scout"], model="m-scout", effort="low")
    backend.compose_skills()

    _record_foreign_manifest(backend)

    roster = backend.get_staff_roster()
    assert roster["status"] == "available"
    by_key = {m["key"]: m for m in roster["staff"]}
    assert "staff.analyst" not in by_key
    # ...and the model/effort join reads the configured provider's snapshot, not
    # the foreign one (which would supply 'codex-model').
    assert (by_key["scout"]["model"], by_key["scout"]["effort"]) == ("m-scout", "low")


def test_retained_key_resolution_still_spans_providers(tmp_path: Path) -> None:
    # Counterpart guard: `_roles_for_role_set_key`'s unbounded scan is
    # deliberately NOT provider-scoped. Resolving a retained key is a different
    # question from listing the dispatchable ones — a key that was ever staffed
    # must always resolve, whichever harness composed it.
    backend = _backend(tmp_path)
    _staff_subagent(backend, "s", ["scout"])
    backend.compose_skills()

    _record_foreign_manifest(backend)

    assert backend._roles_for_role_set_key("scout") == ["scout"]
    assert backend._roles_for_role_set_key("staff.analyst") == ["analyst"]
