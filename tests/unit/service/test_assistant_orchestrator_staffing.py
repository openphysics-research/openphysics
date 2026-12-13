"""Pure-helper tests for the split-AO / joint-AO staffing translation.

``rewrite_main_staff`` rebuilds the main slot from a ``split`` / ``joint`` choice
(subagents preserved, a non-AO role on a main demoted to its own subagent);
``assistant_orchestrator_shape`` classifies a staff list as ``split`` / ``joint``
/ ``custom``. Both are pure — the daemon owns the write, the dashboard mirrors the
shape rule client-side from ``settings.staff``.
"""

from __future__ import annotations

import pytest

from openphysics.service import assistant_orchestrator_shape, rewrite_main_staff

_MM = {"assistant", "orchestrator"}


def _member(slot, roles, *, uid="x", model=None, effort=None):
    return {
        "uid": uid, "slot": slot, "enabled": True,
        "roles": list(roles), "model": model, "effort": effort,
    }


def _mains(staff):
    return {
        frozenset(m["roles"]) for m in staff if m["slot"] == "main"
    }


def _subs(staff):
    return [m for m in staff if m["slot"] == "subagent"]


def test_split_produces_two_single_role_mains() -> None:
    out = rewrite_main_staff([_member("main", ["assistant", "orchestrator"])], "split", _MM)
    assert _mains(out) == {frozenset({"assistant"}), frozenset({"orchestrator"})}


def test_joint_produces_one_merged_main_canonical_order() -> None:
    out = rewrite_main_staff(
        [_member("main", ["assistant"]), _member("main", ["orchestrator"])], "joint", _MM
    )
    main = [m for m in out if m["slot"] == "main"]
    assert len(main) == 1
    # Orchestrator leads (display_order) -> key is orchestrator--assistant.
    assert main[0]["roles"] == ["orchestrator", "assistant"]


def test_subagents_preserved_verbatim() -> None:
    sub = _member("subagent", ["calculator"], uid="keep", model="sonnet", effort="low")
    out = rewrite_main_staff(
        [_member("main", ["assistant", "orchestrator"]), sub], "split", _MM
    )
    assert sub in out  # same dict contents, untouched


def test_model_effort_cleared_on_rebuilt_mains() -> None:
    out = rewrite_main_staff(
        [_member("main", ["assistant", "orchestrator"], model="opus", effort="high")],
        "joint", _MM,
    )
    for m in out:
        if m["slot"] == "main":
            assert m["model"] is None and m["effort"] is None


def test_flip_always_staffs_both_ao_roles() -> None:
    # Only the Orchestrator was on a main; flipping must still staff the Assistant.
    out = rewrite_main_staff([_member("main", ["orchestrator"])], "joint", _MM)
    assert _mains(out) == {frozenset({"assistant", "orchestrator"})}


def test_non_ao_main_role_demoted_to_subagent() -> None:
    out = rewrite_main_staff(
        [_member("main", ["orchestrator", "calculator"], uid="m")], "split", _MM
    )
    # calculator is not destroyed — it becomes its own subagent.
    assert any(m["slot"] == "subagent" and m["roles"] == ["calculator"] for m in out)
    # ...and the mains are the clean AO split.
    assert _mains(out) == {frozenset({"assistant"}), frozenset({"orchestrator"})}


def test_demoted_role_already_subagent_is_not_duplicated() -> None:
    out = rewrite_main_staff(
        [
            _member("main", ["orchestrator", "calculator"], uid="m"),
            _member("subagent", ["calculator"], uid="s"),
        ],
        "split", _MM,
    )
    calc_members = [m for m in out if "calculator" in m["roles"]]
    assert len(calc_members) == 1
    assert calc_members[0]["slot"] == "subagent"


def test_round_trip_split_joint_split_converges_and_keeps_subagents() -> None:
    start = [
        _member("main", ["assistant"], uid="a"),
        _member("main", ["orchestrator"], uid="o"),
        _member("subagent", ["calculator"], uid="c", model="sonnet"),
    ]
    joint = rewrite_main_staff(start, "joint", _MM)
    back = rewrite_main_staff(joint, "split", _MM)
    assert _mains(back) == {frozenset({"assistant"}), frozenset({"orchestrator"})}
    assert any(m["roles"] == ["calculator"] and m["model"] == "sonnet" for m in _subs(back))


def test_bad_value_raises() -> None:
    with pytest.raises(ValueError):
        rewrite_main_staff([_member("main", ["assistant", "orchestrator"])], "split-AO", _MM)


def test_does_not_mutate_input() -> None:
    start = [_member("main", ["assistant", "orchestrator"], uid="m")]
    snapshot = [dict(m) for m in start]
    rewrite_main_staff(start, "split", _MM)
    assert start == snapshot


# --- shape classification ---------------------------------------------------


def test_shape_split() -> None:
    staff = [
        _member("main", ["assistant"]), _member("main", ["orchestrator"]),
        _member("subagent", ["calculator"]),
    ]
    assert assistant_orchestrator_shape(staff, _MM) == "split"


def test_shape_joint() -> None:
    assert assistant_orchestrator_shape(
        [_member("main", ["assistant", "orchestrator"])], _MM
    ) == "joint"


def test_shape_custom_extra_role_on_main() -> None:
    staff = [_member("main", ["orchestrator", "calculator"]), _member("main", ["assistant"])]
    assert assistant_orchestrator_shape(staff, _MM) == "custom"


def test_shape_custom_partial_ao() -> None:
    # Assistant not staffed at all -> neither clean split nor joint.
    assert assistant_orchestrator_shape([_member("main", ["orchestrator"])], _MM) == "custom"
