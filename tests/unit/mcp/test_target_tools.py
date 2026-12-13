"""Unit tests for :mod:`openphysics.mcp.target_tools`."""

from __future__ import annotations

import inspect

import openphysics.formatting as _formatting
from openphysics.errors import ValidationError
from openphysics.mcp.registry import collect_registry
from openphysics.mcp import target_tools


class _RecordingTargetBackend:
    """Minimal in-memory stand-in for the target surface the MCP tools call.

    ``target.propose`` reaches ``backend.store.target_propose`` (the store
    signature is the contract; the revision bump lives in the store insert);
    the lifecycle tools call the ``backend.target_*`` service methods. The
    fake serves both by exposing itself as its own ``store``.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.formatting = _formatting
        self.store = self
        self.row: dict[str, object] = {
            "id": "target-1",
            "label": "Default Target",
            "type": "essential",
            "state": "ready",
            "active": False,
        }
        self.next_error: ValidationError | None = None

    def _maybe_raise(self) -> None:
        if self.next_error is not None:
            error, self.next_error = self.next_error, None
            raise error

    def target_create(self, **kwargs):
        self.calls.append(("target_create", kwargs))
        self._maybe_raise()
        return {**self.row, **{k: v for k, v in kwargs.items() if v is not None}}

    def target_propose(self, **kwargs):
        self.calls.append(("target_propose", kwargs))
        self._maybe_raise()
        return {
            **self.row,
            "state": "draft",
            "active": False,
            **{k: v for k, v in kwargs.items() if v is not None},
        }

    def target_update(self, target_id, **kwargs):
        self.calls.append(("target_update", {"target_id": target_id, **kwargs}))
        self._maybe_raise()
        return {**self.row, "id": target_id, **{k: v for k, v in kwargs.items() if v is not None}}

    def target_get(self, target_id):
        self.calls.append(("target_get", {"target_id": target_id}))
        return {**self.row, "id": target_id}

    def resolve_target(self, ref):
        # Agents reference a target by label; the resolver maps that to the
        # internal id. This single-target fake always resolves to its own id.
        self.calls.append(("resolve_target", {"ref": ref}))
        return self.row["id"]

    def target_transition(self, target_id, *, to_state, reason=None, actor="agent"):
        self.calls.append(
            (
                "target_transition",
                {"target_id": target_id, "to_state": to_state, "reason": reason, "actor": actor},
            )
        )
        self._maybe_raise()
        return {**self.row, "id": target_id, "state": to_state}

    def resume_target(self, target_id, *, reason, actor="human"):
        self.calls.append(
            ("resume_target", {"target_id": target_id, "reason": reason, "actor": actor})
        )
        self._maybe_raise()
        return {**self.row, "id": target_id, "state": "ready", "active": True}

    def accept_blocked(self, target_id, *, reason, actor="human"):
        self.calls.append(
            ("accept_blocked", {"target_id": target_id, "reason": reason, "actor": actor})
        )
        self._maybe_raise()
        return {**self.row, "id": target_id, "state": "completed"}


def _backend_with_target_store() -> _RecordingTargetBackend:
    return _RecordingTargetBackend()


def test_target_propose_sets_actor_and_draft_state() -> None:
    backend = _backend_with_target_store()
    text = target_tools.target_propose(backend, label="Stretchy", type="stretch")
    # Propose always writes draft/inactive; constants carry no information,
    # so the confirm is the identity alone.
    assert "Proposed target `Stretchy`." in text
    name, kwargs = backend.calls[-1]
    assert name == "target_propose"
    assert kwargs["actor"] == "agent"


def test_target_update_signature_does_not_accept_active_field() -> None:
    metadata = target_tools.target_update_target.__mcp_metadata__
    assert "active" not in metadata.signature.parameters, (
        "target.update_target must not expose the dashboard-only `active` flag"
    )


def test_target_update_signature_does_not_accept_state_field() -> None:
    """Lifecycle ``state`` is owned by the per-transition
    modules, never the content-patch surface."""
    metadata = target_tools.target_update_target.__mcp_metadata__
    assert "state" not in metadata.signature.parameters, (
        "target.update_target must not expose ``state``; lifecycle transitions go "
        "through openphysics.workflow.transitions"
    )


def test_target_write_metadata_matches_handler_parameters() -> None:
    """The agent-visible schema and callable parameters must stay in lockstep."""
    for handler in (target_tools.target_propose, target_tools.target_update_target):
        metadata_names = set(handler.__mcp_metadata__.signature.parameters)
        handler_names = set(inspect.signature(handler).parameters) - {"backend"}
        assert metadata_names == handler_names


def test_target_propose_leaves_the_make_plan_default_to_the_project() -> None:
    """Both halves of the tool surface — the agent-visible schema and the
    handler — pass ``None`` when the caller names nothing, so the store
    resolves ``workflow.make_plan_if_none_present`` rather than receiving a
    default the tool invented.
    """
    metadata = target_tools.target_propose.__mcp_metadata__
    assert metadata.signature.parameters["make_plan_if_none_present"].default is None
    handler = inspect.signature(target_tools.target_propose)
    assert handler.parameters["make_plan_if_none_present"].default is None

    backend = _backend_with_target_store()
    target_tools.target_propose(backend, label="Unnamed")
    _, kwargs = backend.calls[-1]
    assert kwargs["make_plan_if_none_present"] is None


def test_target_update_references_by_label_and_forwards_only_changes() -> None:
    backend = _backend_with_target_store()
    target_tools.target_update_target(backend, label="Some Target", type="stretch")
    assert ("resolve_target", {"ref": "Some Target"}) in backend.calls
    name, kwargs = backend.calls[-1]
    assert name == "target_update"
    # The resolved id is forwarded; the `label` reference is never a change
    # (agents cannot rename — that stays a dashboard action).
    assert kwargs == {"target_id": "target-1", "actor": "agent", "type": "stretch"}
    assert "label" not in kwargs


def test_target_writes_forward_suggested_stages() -> None:
    backend = _backend_with_target_store()
    stages = ["regularize", "renormalize"]
    target_tools.target_propose(
        backend, label="Staged Target", suggested_stages=stages
    )
    assert backend.calls[-1][1]["suggested_stages"] == stages

    target_tools.target_update_target(
        backend, label="Staged Target", suggested_stages=stages
    )
    assert backend.calls[-1][1]["suggested_stages"] == stages


def test_target_propose_invalid_type_returns_error_envelope() -> None:
    """daemon-api-contract.md:438 — invalid type returns {ok:false, errors:[...]}
    with no write. The MCP target.* surface mirrors the daemon HTTP contract."""

    backend = _backend_with_target_store()
    backend.next_error = ValidationError("type must be one of ['essential', 'stretch'].")
    text = target_tools.target_propose(backend, label="X", type="bogus")
    assert "rejected" in text
    assert "type" in text


def test_target_update_validation_error_returns_envelope() -> None:
    backend = _backend_with_target_store()
    backend.next_error = ValidationError("type must be one of [...]")
    text = target_tools.target_update_target(backend, label="Some Target", type="bogus")
    assert "rejected" in text
    assert "type must be one of [...]" in text


def test_target_get_round_trips_through_the_store() -> None:
    backend = _backend_with_target_store()
    text = target_tools.target_get_target(backend, label="Default Target")
    # Read formatter surfaces the target's label (the agent-facing reference),
    # reached by resolving the label to the internal id first.
    assert "Default Target" in text
    names = [name for name, _ in backend.calls]
    assert "resolve_target" in names and "target_get" in names


def test_target_propose_forwards_suggested_artifacts() -> None:
    backend = _backend_with_target_store()
    target_tools.target_propose(
        backend, label="Lit", suggested_artifacts=["arXiv:2401.01234", "notes.md"]
    )
    name, kwargs = backend.calls[-1]
    assert name == "target_propose"
    assert kwargs["suggested_artifacts"] == ["arXiv:2401.01234", "notes.md"]


def test_target_update_forwards_suggested_artifacts() -> None:
    backend = _backend_with_target_store()
    target_tools.target_update_target(
        backend, label="Some Target", suggested_artifacts=["a.md"]
    )
    name, kwargs = backend.calls[-1]
    assert name == "target_update"
    assert kwargs["suggested_artifacts"] == ["a.md"]


def test_get_target_formatter_shows_artifacts_line() -> None:
    from openphysics.formatting.target import format_target_get_target

    text = format_target_get_target(
        {
            "id": "t-1",
            "label": "L",
            "suggested_artifacts": ["openphysics-imports/a.pdf", "arXiv:1"],
        }
    )
    assert "Source references:" in text
    assert "`openphysics-imports/a.pdf`" in text
    assert "`arXiv:1`" in text


def test_target_transition_forwards_to_state_with_agent_actor() -> None:
    backend = _backend_with_target_store()
    text = target_tools.target_transition(
        backend, label="Default Target", to_state="ready"
    )
    assert "Transitioned target `Default Target` [ready]" in text
    name, kwargs = backend.calls[-1]
    assert name == "target_transition"
    assert kwargs["to_state"] == "ready"
    assert kwargs["actor"] == "agent"


def test_target_transition_invalid_edge_returns_error_envelope() -> None:
    backend = _backend_with_target_store()
    backend.next_error = ValidationError(
        "target transition 'draft' → 'inflight' is not an available edge"
    )
    text = target_tools.target_transition(
        backend, label="Some Target", to_state="inflight"
    )
    assert "rejected" in text
    assert "not an available edge" in text


def test_target_resume_commits_with_the_agent_actor() -> None:
    backend = _backend_with_target_store()
    text = target_tools.target_resume(
        backend, label="Default Target", reason="the user answered the blocker"
    )
    assert "Transitioned target `Default Target` [ready]" in text
    name, kwargs = backend.calls[-1]
    assert name == "resume_target"
    assert kwargs == {
        "target_id": "target-1",
        "reason": "the user answered the blocker",
        "actor": "agent",
    }


def test_target_accept_blocked_commits_with_the_agent_actor() -> None:
    backend = _backend_with_target_store()
    text = target_tools.target_accept_blocked(
        backend, label="Default Target", reason="the blocker is non-essential"
    )
    assert "Transitioned target `Default Target` [completed]" in text
    name, kwargs = backend.calls[-1]
    assert name == "accept_blocked"
    assert kwargs == {
        "target_id": "target-1",
        "reason": "the blocker is non-essential",
        "actor": "agent",
    }


def test_the_setting_gated_refusal_returns_each_tool_s_own_envelope() -> None:
    """The refusal names the tool the agent called, so the recovery it reads
    (`workflow.auto_target`) is attached to the right gesture."""
    for handler, tool_id in (
        (target_tools.target_resume, "target.resume"),
        (target_tools.target_accept_blocked, "target.accept_blocked"),
    ):
        backend = _backend_with_target_store()
        backend.next_error = ValidationError(
            "resume/accepting a blocked target is the user's decision: it is "
            "committable by agents only under the effective "
            "workflow.auto_target setting (or workflow.full_auto)."
        )
        text = handler(backend, label="Default Target", reason="x")
        assert f"{tool_id} rejected" in text
        assert "workflow.auto_target" in text


def test_all_target_tools_register_with_target_classification() -> None:
    registry = collect_registry([target_tools])
    assert set(registry) == {
        "target.propose",
        "target.update_target",
        "target.get_target",
        "target.list_targets",
        "target.transition",
        "target.accept_incomplete",
        "target.resume",
        "target.accept_blocked",
        "target.complete",
    }
    for tool_id, (metadata, _) in registry.items():
        assert metadata.classification == "target", tool_id
        assert metadata.namespace == "target"
        assert metadata.capability_owner is None


def test_get_target_marks_completed_dependencies() -> None:
    from openphysics.formatting.target import format_target_get_target

    text = format_target_get_target(
        {
            "label": "Gated",
            "type": "essential",
            "state": "draft",
            "dependencies": ["Done prereq", "Open prereq"],
            "dependency_states": {"Done prereq": "completed", "Open prereq": "ready"},
        }
    )
    # Each dependency carries its gate state so the reader never has to fetch
    # the other targets just to learn whether the gate is cleared.
    assert "- (completed) `Done prereq`" in text
    # The real state renders — "incomplete" hid the difference between a
    # target mid-flight and one that no longer exists.
    assert "- (ready) `Open prereq`" in text


def test_get_target_renders_suggested_stages_in_order() -> None:
    from openphysics.formatting.target import format_target_get_target

    text = format_target_get_target(
        {
            "label": "Stepped",
            "type": "essential",
            "state": "draft",
            "suggested_stages": ["regularize", "renormalize"],
        }
    )
    assert "Suggested Stages:" in text
    assert "  1. regularize" in text
    assert "  2. renormalize" in text


def test_target_update_renders_the_revision_warning(project_root) -> None:
    # Driven against the real service, not the fake: the bump's warning is built
    # in the store's edit path and must survive all the way to the text the
    # agent reads. `formatting/target.py` renders it, so the agent whose edit
    # superseded a loop learns what it superseded — the dashboard's human does.
    from openphysics.service import BackendService
    from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued

    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(
        label="Revised", deliverables=["d"], state="ready", actor="human"
    )
    target_id = target["id"]
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    brief = service.store.upsert_communication(
        kind="brief",
        role_set="scout",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"objective": "o", "shared_directory": "/w/shared-1"},
    )
    service.store.upsert_communication(
        kind="report",
        role_set="scout",
        target_id=target_id,
        revision=0,
        round=1,
        brief_id=brief["id"],
        payload={"summary": "a closed round"},
    )
    # The dispatch is over, so the edit is no longer refused.
    service.target_transition(target_id, to_state="ready", actor="human")

    # The agent's edit stages: the revision carries produced work, and the bump
    # is the user's to sanction.
    staged = target_tools.target_update_target(
        service, label="Revised", deliverables=["reworked"]
    )
    assert "Staged your edit to target `Revised`" in staged

    # The accept is the bump, and its warning names what was superseded.
    accepted = service.store.resolve_target_pending_edit(target_id, accept=True)
    assert accepted["revision"] == 1
    assert "Superseded now:" in accepted["revision_warning"]


def test_target_update_target_renders_the_demotion(project_root) -> None:
    """A workless agent edit applies without a bump and withdraws the sign-off;
    the render says so, or the agent reads the draft state as someone else's."""
    from openphysics.service import BackendService
    from openphysics.workflow.transitions import draft_to_ready

    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(
        label="Fresh", deliverables=["d"], state="draft", actor="human"
    )
    draft_to_ready.apply(service.store, target["id"], actor="human")

    text = target_tools.target_update_target(
        service, label="Fresh", deliverables=["reworked"]
    )

    assert "Demoted ready → draft" in text
    assert service.store.target_get(target["id"])["state"] == "draft"


def test_target_transition_non_reopen_renders_no_revision_warning(project_root) -> None:
    from openphysics.service import BackendService

    service = BackendService(project_root)
    service.initialize_project()
    service.store.target_create(label="Plain", state="ready", actor="human")

    # ready → draft does not bump the revision, so nothing is appended.
    text = target_tools.target_transition(service, label="Plain", to_state="draft")
    assert "Transitioned target `Plain` [draft]" in text
    assert "superseded" not in text.lower()


def test_update_target_formatter_names_the_demotion_cause() -> None:
    from openphysics.formatting.target import format_target_update_target

    text = format_target_update_target(
        {
            "ok": True,
            "target": {
                "id": "t-1", "label": "L", "state": "draft",
                "demoted_from": "ready",
            },
        }
    )
    assert "Demoted ready → draft" in text
    assert "this edit" in text
    plain = format_target_update_target(
        {"ok": True, "target": {"id": "t-1", "label": "L", "state": "ready"}}
    )
    assert "Demoted" not in plain
