"""Critic-induction staffing contract.

Per the skill-authoring reference (skill-authoring.md), Staffing model: the user staffs
authors only; the composer induces one composed Critic staff member per author
staff member, equal to the author's adversary projection (each elementary author
role with an adversary maps to that critic; non-adversary roles drop). A user
may not staff a Critic role directly. The adversary mapping is sourced from each
critic role file's `reviews` field.

These assertions lock the rule in `openphysics.skills.compositor`:
`_induce_critic_staff` (the projection + dedup) and the `user_authored_critic_staff`
diagnostic in `build_staff_plan`.
"""
from __future__ import annotations

import pytest

from openphysics.skills import load_builtin_source_library
from openphysics.skills.compositor import build_staff_plan


@pytest.fixture(scope="module")
def known_roles():
    return {r.role_id: r for r in load_builtin_source_library().list_role_metadata()}


def _main():
    return {"uid": "main", "slot": "main", "enabled": True, "roles": ["assistant", "orchestrator"]}


def _sub(uid, roles, *, model=None, effort=None, enabled=True):
    return {"uid": uid, "slot": "subagent", "enabled": enabled, "roles": roles, "model": model, "effort": effort}


def _plan(known_roles, staff):
    plan, diagnostics = build_staff_plan(staff, known_roles)
    return plan, diagnostics


def _subagent_role_sets(plan):
    return sorted(tuple(m.roles) for m in plan.members if m.slot == "subagent")


def _critic_for_uid(plan, author_uid):
    for m in plan.members:
        if m.uid == f"{author_uid}:critic":
            return m
    return None


def test_reviews_declared_on_every_critic(known_roles):
    """Every `<author>-critic` role declares `reviews: <author>` — the adversary
    map the induction rule reads."""
    critics = {rid: meta.reviews for rid, meta in known_roles.items() if rid.endswith("-critic")}
    assert critics == {
        "calculator-critic": "calculator",
        "coder-critic": "coder",
        "digester-critic": "digester",
        "writer-critic": "writer",
    }


def test_shipped_reviews_map_is_valid():
    """The shipped role library passes the `reviews` integrity check (targets
    resolve; no two Critics review the same author)."""
    from openphysics.skills.library import _validate_role_reviews, load_builtin_source_library

    blocks = {
        str(b.metadata.get("role_id")): b
        for b in load_builtin_source_library().blocks
        if b.kind == "role"
    }
    assert _validate_role_reviews(blocks) == []


def test_reviews_integrity_diagnostics():
    """`reviews` pointing at a nonexistent role, or two Critics reviewing one
    author, are hard errors."""
    from types import SimpleNamespace

    from openphysics.skills.library import _validate_role_reviews

    def blk(meta):
        return SimpleNamespace(metadata=meta, path="x.md", block_id="role.x", kind="role")

    bad_target = {"calculator-critic": blk({"reviews": "nope"})}
    assert any(d.code == "unresolved_reviews_target" for d in _validate_role_reviews(bad_target))

    duplicate = {
        "calculator": blk({}),
        "calculator-critic": blk({"reviews": "calculator"}),
        "x-critic": blk({"reviews": "calculator"}),
    }
    assert any(d.code == "duplicate_reviews_target" for d in _validate_role_reviews(duplicate))


@pytest.mark.parametrize(
    "author,critic",
    [
        ("calculator", "calculator-critic"),
        ("coder", "coder-critic"),
        ("digester", "digester-critic"),
        ("writer", "writer-critic"),
    ],
)
def test_single_author_induces_its_critic(known_roles, author, critic):
    plan, diagnostics = _plan(known_roles, [_main(), _sub("a", [author])])
    assert plan is not None, [d.code for d in diagnostics if d.severity == "error"]
    induced = _critic_for_uid(plan, "a")
    assert induced is not None and induced.roles == (critic,)


@pytest.mark.parametrize("author", ["scout", "editor", "reviewer", "curator", "cartographer", "analyst"])
def test_non_adversary_author_induces_no_critic(known_roles, author):
    plan, _ = _plan(known_roles, [_main(), _sub("a", [author])])
    assert plan is not None
    assert _critic_for_uid(plan, "a") is None


def test_composed_author_induces_composed_critic_projection(known_roles):
    """A composed author induces one composed critic; non-adversary roles drop."""
    plan, _ = _plan(known_roles, [_main(), _sub("a", ["scout", "digester", "calculator"])])
    induced = _critic_for_uid(plan, "a")
    assert induced is not None
    # display_order-sorted, scout dropped (no adversary).
    assert induced.roles == ("calculator-critic", "digester-critic")


def test_induced_critic_inherits_author_model_effort(known_roles):
    plan, _ = _plan(known_roles, [_main(), _sub("a", ["calculator"], model="claude-opus-4-8", effort="high")])
    induced = _critic_for_uid(plan, "a")
    assert induced is not None
    assert induced.model == "claude-opus-4-8"
    assert induced.effort == "high"


def test_distinct_authors_sharing_a_role_induce_distinct_critics(known_roles):
    plan, _ = _plan(known_roles, [_main(), _sub("a", ["calculator", "coder"]), _sub("b", ["calculator", "digester"])])
    assert _critic_for_uid(plan, "a").roles == ("calculator-critic", "coder-critic")
    assert _critic_for_uid(plan, "b").roles == ("calculator-critic", "digester-critic")


def test_same_critic_projection_is_deduped(known_roles):
    """Two author sets projecting to the same critic set share one induced critic."""
    plan, _ = _plan(known_roles, [_main(), _sub("a", ["calculator"]), _sub("b", ["scout", "calculator"])])
    critic_sets = [m.roles for m in plan.members if m.slot == "subagent" and m.roles == ("calculator-critic",)]
    assert len(critic_sets) == 1


def test_user_staffed_critic_is_rejected(known_roles):
    plan, diagnostics = _plan(known_roles, [_main(), _sub("a", ["calculator-critic"])])
    assert plan is None
    assert any(d.code == "user_authored_critic_staff" for d in diagnostics if d.severity == "error")


def test_composed_critic_with_author_is_rejected(known_roles):
    """A self-review slot (author + its own critic) is rejected by Rule 7."""
    plan, diagnostics = _plan(known_roles, [_main(), _sub("a", ["calculator", "calculator-critic"])])
    assert plan is None
    assert any(d.code == "user_authored_critic_staff" for d in diagnostics if d.severity == "error")


def test_critic_on_main_slot_is_rejected(known_roles):
    """Rule 7 fires on any slot, not just subagent."""
    plan, diagnostics = _plan(
        known_roles, [{"uid": "main", "slot": "main", "enabled": True, "roles": ["calculator-critic"]}]
    )
    assert plan is None
    assert any(d.code == "user_authored_critic_staff" for d in diagnostics if d.severity == "error")


def test_duplicate_user_uid_is_rejected(known_roles):
    plan, diagnostics = _plan(known_roles, [_main(), _sub("x", ["calculator"]), _sub("x", ["scout"])])
    assert plan is None
    assert any(d.code == "duplicate_staff_uid" for d in diagnostics if d.severity == "error")


def test_shared_critic_enabled_when_any_author_enabled(known_roles):
    """A disabled author must not suppress the critic an enabled sibling needs."""
    plan, _ = _plan(
        known_roles,
        [_main(), _sub("a", ["calculator"], enabled=False), _sub("b", ["scout", "calculator"], enabled=True)],
    )
    critic = next(m for m in plan.members if m.roles == ("calculator-critic",))
    assert critic.enabled is True
    # representative is the first *enabled* author -> b
    assert critic.uid == "b:critic"


def test_shared_critic_inherits_enabled_representative_model_effort(known_roles):
    plan, _ = _plan(
        known_roles,
        [
            _main(),
            _sub("a", ["calculator"], enabled=False, model="m-a", effort="low"),
            _sub("b", ["scout", "calculator"], enabled=True, model="m-b", effort="high"),
        ],
    )
    critic = next(m for m in plan.members if m.roles == ("calculator-critic",))
    assert (critic.model, critic.effort) == ("m-b", "high")


def test_induced_uid_disambiguates_against_user_uid(known_roles):
    """A user uid colliding with the induced <author>:critic uid is disambiguated."""
    plan, _ = _plan(known_roles, [_main(), _sub("a", ["calculator"]), _sub("a:critic", ["scout"])])
    uids = sorted(m.uid for m in plan.members if m.slot == "subagent")
    assert uids == ["a", "a:critic", "a:critic:critic"]
