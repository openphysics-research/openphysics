"""Per-transition coverage for the target-state machine."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.workflow import (
    InvalidTransition,
    TARGET_STATES,
    TARGET_TRANSITIONS,
    validate_target_transition,
)
from openphysics.workflow.transitions import (
    AGENT_TRANSITION_EDGES,
    SYSTEM_OWNED_EDGES,
    apply_target_transition,
    blocked_to_completed,
    draft_to_ready,
    inflight_to_blocked,
    inflight_to_completed,
    inflight_to_ready,
    queued_to_completed,
    queued_to_inflight,
    queued_to_ready,
    ready_to_completed,
    ready_to_draft,
    ready_to_queued,
)


# Edge → the one module that applies it. Five edges are absent by design and
# listed in `_REGISTRY_FREE_EDGES`: the two source-state-parameterized modules
# (`hand_complete`, `resume`) and the three demotion edges the store's edit path
# writes as `demote_on_edit`.
_TRANSITION_MODULES = {
    ("draft", "ready"): draft_to_ready,
    ("ready", "queued"): ready_to_queued,
    ("queued", "inflight"): queued_to_inflight,
    ("queued", "ready"): queued_to_ready,
    ("inflight", "completed"): inflight_to_completed,
    ("inflight", "blocked"): inflight_to_blocked,
    ("inflight", "ready"): inflight_to_ready,
    ("ready", "draft"): ready_to_draft,
    ("ready", "completed"): ready_to_completed,
    ("queued", "completed"): queued_to_completed,
    ("blocked", "completed"): blocked_to_completed,
}

_HAND_COMPLETE_EDGE = ("draft", "completed")

# Edges no dispatch-registry module serves. `hand_complete` and `resume` are
# parameterized by their source state; the three demotion edges and the two
# continuation edges into `ready` are written directly by the store's edit path
# (`demote_on_edit` / `reready_on_edit`), which is why they are unrequestable.
_REGISTRY_FREE_EDGES = frozenset(
    {
        _HAND_COMPLETE_EDGE,
        ("blocked", "ready"),
        ("completed", "ready"),
        ("queued", "draft"),
        ("blocked", "draft"),
        ("completed", "draft"),
    }
)

# Each operation's canonical actor (matches the module's default).
_OPERATION_ACTOR = {
    "draft_to_ready": "human",
    "ready_to_queued": "system",
    "queued_to_inflight": "system",
    "queued_to_ready": "system",
    "inflight_to_completed": "system",
    "inflight_to_blocked": "system",
    "inflight_to_ready": "system",
    "ready_to_draft": "human",
    "ready_to_completed": "agent",
    "queued_to_completed": "agent",
    "blocked_to_completed": "agent",
}

# Forward walk to seed a target in each state via legal edges.
_FORWARD_PATH = {
    "draft": [],
    "ready": [draft_to_ready],
    "queued": [draft_to_ready, ready_to_queued],
    "inflight": [draft_to_ready, ready_to_queued, queued_to_inflight],
    "blocked": [draft_to_ready, ready_to_queued, queued_to_inflight, inflight_to_blocked],
    "completed": [
        draft_to_ready,
        ready_to_queued,
        queued_to_inflight,
        inflight_to_completed,
    ],
}


def _make_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _create_target_in_state(service: BackendService, state: str) -> str:
    target = service.store.target_create(
        label=f"Target {state}",
        type="essential",
        deliverables=["thing"],
        state="draft",
        actor="human",
    )
    target_id = target["id"]
    for module in _FORWARD_PATH[state]:
        module.apply(service.store, target_id, actor=_OPERATION_ACTOR[module.OPERATION])
    return target_id


@pytest.mark.parametrize(
    ("from_state", "to_state"),
    sorted(set(TARGET_TRANSITIONS) - _REGISTRY_FREE_EDGES),
)
def test_each_transition_applies(
    project_root: Path, from_state: str, to_state: str
) -> None:
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, from_state)
    revision_before = service.store.get_revision("targets")

    module = _TRANSITION_MODULES[(from_state, to_state)]
    actor = _OPERATION_ACTOR[module.OPERATION]
    module.apply(service.store, target_id, actor=actor)

    after = service.store.target_get(target_id)
    assert after["state"] == to_state
    assert service.store.get_revision("targets") == revision_before + 1

    entries = service.store.get_change_log(limit=10)
    state_entries = [
        e for e in entries
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_entries, "expected a change_log row recording the transition"
    latest = state_entries[0]
    assert latest.operation == module.OPERATION
    assert latest.old_value == from_state
    assert latest.new_value == to_state
    assert latest.actor == actor


def test_transition_graph_shape() -> None:
    """The graph is the six-state, seventeen-edge lifecycle: the dispatch,
    verdict and revert edges, the two continuation edges into ``ready``, the four
    re-approval demotions, the three acceptance-completions, and hand-complete's
    ``draft → completed``."""
    assert set(TARGET_STATES) == {
        "draft", "ready", "queued", "inflight", "blocked", "completed",
    }
    assert len(TARGET_TRANSITIONS) == 17
    assert set(_TRANSITION_MODULES) == set(TARGET_TRANSITIONS) - _REGISTRY_FREE_EDGES


def test_validate_rejects_every_disallowed_pair() -> None:
    for current in TARGET_STATES:
        for candidate in TARGET_STATES:
            if (current, candidate) in TARGET_TRANSITIONS:
                validate_target_transition(current, candidate)
            elif current == candidate:
                # Same-state validation is not in TARGET_TRANSITIONS but
                # is conceptually a no-op; validate_target_transition
                # treats it as rejected per the contract (only explicit
                # transitions are allowed).
                with pytest.raises(InvalidTransition):
                    validate_target_transition(current, candidate)
            else:
                with pytest.raises(InvalidTransition):
                    validate_target_transition(current, candidate)


def test_validate_rejects_unknown_states() -> None:
    with pytest.raises(InvalidTransition):
        validate_target_transition("unknown", "ready")
    with pytest.raises(InvalidTransition):
        validate_target_transition("ready", "made_up")


def test_apply_rejects_when_db_state_diverges_from_caller(project_root: Path) -> None:
    """If the DB state has moved on, apply re-validates and rejects."""
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "queued")
    queued_to_inflight.apply(service.store, target_id, actor="system")

    # Caller asks for inflight → completed (legal); DB is now inflight, so OK.
    inflight_to_completed.apply(service.store, target_id, actor="system")

    # Caller asks for queued → inflight again; DB is completed, so rejected.
    with pytest.raises(InvalidTransition):
        queued_to_inflight.apply(service.store, target_id, actor="system")


def test_apply_rejects_wrong_module_for_shared_to_state(project_root: Path) -> None:
    """Several legal edges land on ``ready`` (``draft → ready``, ``queued →
    ready``, ``inflight → ready``, ``blocked → ready``, ``completed → ready``).
    The per-transition modules must enforce ``current_state == from_state`` so a
    wrongly chosen module errors instead of silently writing the wrong
    ``operation`` to change_log.
    """
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "inflight")

    # Target is currently 'inflight'. draft → ready also lands on 'ready', but
    # only `inflight_to_ready` is the right module here.
    with pytest.raises(InvalidTransition):
        draft_to_ready.apply(service.store, target_id, actor="human")

    result = inflight_to_ready.apply(service.store, target_id, actor="system")
    assert result["state"] == "ready"

    state_rows = [
        e
        for e in service.store.get_change_log(limit=20)
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_rows
    assert state_rows[0].operation == "inflight_to_ready"


# --- target.transition dispatch surface (DF4-1) --------------------------


@pytest.mark.parametrize(("from_state", "to_state"), sorted(AGENT_TRANSITION_EDGES))
def test_apply_target_transition_dispatches_each_agent_edge(
    project_root: Path, from_state: str, to_state: str
) -> None:
    """The single dispatch surface fires every agent-requestable edge,
    selecting the right module from the target's current state. This is the
    reachability guard: each agent edge in the graph has a working caller,
    which the dead transition graph (DF4-1) lacked."""
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, from_state)

    result = apply_target_transition(service.store, target_id, to_state, actor="agent")

    assert result["state"] == to_state
    state_rows = [
        e
        for e in service.store.get_change_log(limit=10)
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_rows
    assert state_rows[0].operation == _TRANSITION_MODULES[(from_state, to_state)].OPERATION


@pytest.mark.parametrize("to_state", ["completed", "blocked"])
def test_apply_target_transition_refuses_daemon_owned_verdict(
    project_root: Path, to_state: str
) -> None:
    """The terminal verdicts are the daemon's report-gated decision; the
    agent/client dispatch surface refuses them and leaves the target inflight."""
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "inflight")

    with pytest.raises(InvalidTransition):
        apply_target_transition(service.store, target_id, to_state, actor="agent")

    assert service.store.target_get(target_id)["state"] == "inflight"


def test_apply_target_transition_rejects_edge_absent_from_graph(
    project_root: Path,
) -> None:
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "draft")

    # draft → inflight is not an edge in the transition graph.
    with pytest.raises(InvalidTransition):
        apply_target_transition(service.store, target_id, "inflight", actor="agent")


def test_apply_target_transition_rejects_unknown_to_state(project_root: Path) -> None:
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "ready")

    with pytest.raises(InvalidTransition):
        apply_target_transition(service.store, target_id, "made_up", actor="agent")


def test_agent_transition_edges_is_the_registry_minus_daemon_owned() -> None:
    """The advertised set tracks the dispatch registry, not the state graph.

    An edge the graph allows but no module serves — every ``_REGISTRY_FREE_EDGES``
    member — must not be advertised: deriving this set from ``TARGET_TRANSITIONS``
    would name edges whose every call fails, in the tool description and in the
    dispatcher's own "allowed from" error text."""
    assert AGENT_TRANSITION_EDGES == frozenset(_TRANSITION_MODULES) - SYSTEM_OWNED_EDGES
    assert AGENT_TRANSITION_EDGES == {
        ("draft", "ready"), ("ready", "draft"), ("inflight", "ready"),
    }
    for edge in _REGISTRY_FREE_EDGES:
        assert edge not in AGENT_TRANSITION_EDGES, edge
    assert ("inflight", "completed") in SYSTEM_OWNED_EDGES
    assert ("inflight", "blocked") in SYSTEM_OWNED_EDGES
    assert ("inflight", "completed") not in AGENT_TRANSITION_EDGES


def test_the_retired_reopen_edges_are_not_requestable(project_root: Path) -> None:
    """`blocked → ready` and `completed → ready` are reached only through resume
    or the re-ready of a bumping edit; a raw transition request finds no edge."""
    service = _make_service(project_root)
    for state in ("blocked", "completed"):
        target_id = _create_target_in_state(service, state)
        with pytest.raises(InvalidTransition):
            apply_target_transition(service.store, target_id, "ready", actor="agent")


def test_acceptance_completion_edges_are_system_owned_not_agent_requestable() -> None:
    """The three acceptance-completion edges (reached only via accept_incomplete /
    accept_blocked's direct apply()) must NOT be bare `target.transition`-requestable,
    else the review gate could be bypassed by a raw transition."""
    for edge in (("ready", "completed"), ("queued", "completed"), ("blocked", "completed")):
        assert edge in SYSTEM_OWNED_EDGES, edge
        assert edge not in AGENT_TRANSITION_EDGES, edge


def test_acceptance_completion_edge_refused_via_generic_transition(project_root: Path) -> None:
    """A raw `apply_target_transition(..., 'completed')` from blocked is refused as
    daemon-owned — completion flows only through the gated acceptance tools."""
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "blocked")
    with pytest.raises(InvalidTransition):
        apply_target_transition(service.store, target_id, "completed", actor="agent")


# `birth` is the state a target is created in with no inbound transition edge.
# `POST /target/create` writes `ready`; `target.propose` writes `draft` — both are
# entry states reachable without a transition.
_BIRTH_STATES = frozenset({"draft", "ready"})


def test_every_consumed_state_is_reachable() -> None:
    """Static-graph reachability guard (DF4-1 root cause).

    Every state that some wired transition fires *from* must be reachable: it is a
    birth state, or some edge lands on it. DF4-1 was exactly this property failing
    — ``inflight → complete`` consumed ``inflight`` while no edge produced it, so
    the whole lifecycle was dead. A future edit that wires a transition from an
    unreachable state fails here at the graph level, before any runtime row walk.
    """
    inbound_states = {to_state for (_from, to_state) in TARGET_TRANSITIONS}
    reachable = inbound_states | _BIRTH_STATES
    consumed_states = {from_state for (from_state, _to) in TARGET_TRANSITIONS}
    unreachable = consumed_states - reachable
    assert not unreachable, (
        f"transitions fire from unreachable state(s) {sorted(unreachable)}: no edge "
        f"lands on them and they are not birth states {sorted(_BIRTH_STATES)}."
    )


def test_all_states_reachable_from_birth() -> None:
    """Every target state is reachable from a birth state via the edge graph.

    Stronger than the per-edge guard: a BFS over ``TARGET_TRANSITIONS`` from the
    birth states must cover every ``TARGET_STATES`` member, so no state is
    stranded (reachable only from another equally-stranded state).
    """
    adjacency: dict[str, set[str]] = {}
    for from_state, to_state in TARGET_TRANSITIONS:
        adjacency.setdefault(from_state, set()).add(to_state)
    seen = set(_BIRTH_STATES)
    frontier = list(_BIRTH_STATES)
    while frontier:
        current = frontier.pop()
        for nxt in adjacency.get(current, ()):
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    stranded = set(TARGET_STATES) - seen
    assert not stranded, f"states unreachable from birth via the graph: {sorted(stranded)}"


def test_backend_target_transition_method(project_root: Path) -> None:
    # draft → ready as the human: the agent path is gated on
    # ``workflow.auto_target`` (test_target_promotion_gate.py).
    service = _make_service(project_root)
    target_id = _create_target_in_state(service, "draft")

    result = service.target_transition(target_id, to_state="ready", actor="human")
    assert result["state"] == "ready"


# --- draft → ready edge policies -----------------------------------------


def test_draft_to_ready_focuses_the_target(project_root: Path) -> None:
    """Readying a draft (the Accept button) also focuses it: one press both
    sets ``ready`` and adds the target to the active dispatch set."""
    service = _make_service(project_root)
    target = service.store.target_create(
        label="Focus me", deliverables=["derive X"], state="draft", actor="human"
    )
    assert target["active"] is False

    result = draft_to_ready.apply(service.store, target["id"], actor="human")
    assert result["state"] == "ready"
    assert result["active"] is True

    # The focus is audited as its own ``active`` field change.
    active_rows = [
        e
        for e in service.store.get_change_log(limit=20)
        if e.target_id == target["id"] and e.field == "active"
    ]
    assert active_rows
    assert active_rows[0].old_value == "0"
    assert active_rows[0].new_value == "1"


def test_draft_to_ready_refuses_empty_deliverables(project_root: Path) -> None:
    """A target with nothing to produce is not dispatchable, so the edge
    refuses it and the target stays a draft."""
    service = _make_service(project_root)
    target = service.store.target_create(
        label="Empty", deliverables=[], state="draft", actor="human"
    )

    with pytest.raises(ValidationError):
        draft_to_ready.apply(service.store, target["id"], actor="human")

    after = service.store.target_get(target["id"])
    assert after["state"] == "draft"
    assert after["active"] is False


def test_the_failed_dispatch_revert_does_not_focus(project_root: Path) -> None:
    """``draft → ready`` and ``resume`` focus; the failed-dispatch revert does
    not. A target readied via ``POST /target/create`` and reverted out of
    ``inflight`` keeps whatever focus it had."""
    service = _make_service(project_root)
    target = service.store.target_create(
        label="Reverted",
        deliverables=["x"],
        state="ready",
        active=False,
        actor="human",
    )
    tid = target["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_ready.apply(service.store, tid, actor="system")

    reverted = service.store.target_get(tid)
    assert reverted["state"] == "ready"
    assert reverted["active"] is False


def test_completion_clears_active(project_root: Path) -> None:
    """Reaching ``completed`` leaves the active dispatch set: the edge clears
    ``active`` in the same transaction, audited as its own field change."""
    service = _make_service(project_root)
    target = service.store.target_create(
        label="Finish me",
        deliverables=["x"],
        state="ready",
        active=True,
        actor="human",
    )
    tid = target["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    result = inflight_to_completed.apply(service.store, tid, actor="system")

    assert result["state"] == "completed"
    assert result["active"] is False
    active_rows = [
        e
        for e in service.store.get_change_log(limit=20)
        if e.target_id == tid and e.field == "active"
    ]
    assert active_rows
    assert active_rows[0].old_value == "1"
    assert active_rows[0].new_value == "0"
