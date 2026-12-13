"""The ``composition_state`` serve block (get-status-overhaul-v2 §3).

Task #10's stale-main-bundle comparison projected agent-side: the calling
session's bind-time ``composed_bundle_hash`` against the current manifest's
hash for its role-set key. Persona recomposed → ``persona`` (the signal
names the persona skill, with the active harness's invocation character); role
set no longer composed → ``thread_pinned``
(only a fresh thread recovers). Empty while current or before an identity
bind. The block rides the ``adapter_bundle`` domain, so a standing stale
state renders once per recompose, never as an every-turn nag.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


_MAIN_KEY = "orchestrator--assistant"


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _block(service: BackendService, session_id: str, **kwargs):
    result = service.get_workflow_status(
        role_set=_MAIN_KEY, session_id=session_id, **kwargs
    )
    return result["subscriptions"].get("composition_state")


def test_empty_before_identity_bind_and_while_current(project_root: Path) -> None:
    service = _backend(project_root)
    # No bind stamp yet: nothing to compare.
    assert _block(service, "s-unbound")["status"] == "empty"
    # Bound under the current composition: current.
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    assert _block(service, "s1")["status"] == "empty"


def test_recomposed_persona_names_the_skill(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    # A provider flip recomposes the harness-gated main fragments, so the
    # merged main's bundle content genuinely changes.
    service.update_provider_setting("codex")
    service.compose_skills()
    block = _block(service, "s1")
    assert block["status"] == "available"
    assert block["data"]["stale_surfaces"] == "persona"
    # The merged main is the bare `openphysics` skill, and the summary spells
    # the invocation with the now-active harness's character.
    assert block["data"]["persona_skill"] == "openphysics"
    assert "`$openphysics`" in block["summary"]
    assert "recomposed after this thread started" in block["summary"]


def test_persona_skill_takes_the_active_harness_character(project_root: Path) -> None:
    """The same summary on Claude Code spells the invocation with `/`."""
    service = _backend(project_root)
    service.update_provider_setting("codex")
    service.compose_skills()
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.update_provider_setting("claude_code")
    service.compose_skills()
    block = _block(service, "s1")
    assert block["status"] == "available"
    assert "`/openphysics`" in block["summary"]


def test_removed_role_set_is_thread_pinned(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    # The AO split removes the merged main bundle outright.
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    block = _block(service, "s1")
    assert block["status"] == "available"
    assert block["data"]["stale_surfaces"] == "thread_pinned"
    assert "no longer part of the current staffing" in block["summary"]


def test_wind_down_serve_takes_no_full_note(project_root: Path) -> None:
    """The unresolved-key note says ``full`` has no effect. Here it does: the
    serve substituted an expandable block for the removed role set, and ``full``
    is what re-shows it once the cursor has collapsed it."""
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.set_assistant_orchestrator("split")
    service.compose_skills()

    result = service.get_workflow_status(
        role_set=_MAIN_KEY, session_id="s1", full=True
    )
    assert list(result["subscriptions"]) == ["composition_state"]
    assert not any("full=true" in w for w in result["warnings"])
    # The key itself is still reported unresolvable — only the note is off.
    assert any("role-set key" in w for w in result["warnings"])
    # And the effect the note denied is real.
    assert _block(service, "s1") is None
    assert _block(service, "s1", full=True)["status"] == "available"


def test_stale_state_renders_once_per_recompose(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.update_provider_setting("codex")
    service.compose_skills()
    assert _block(service, "s1")["status"] == "available"
    # Next serve: adapter_bundle unchanged since the last serve — the block
    # collapses with everything else (edge, not a standing nag).
    assert _block(service, "s1") is None
    # full=true re-shows it.
    assert _block(service, "s1", full=True)["status"] == "available"


def test_split_persona_skill_is_named_for_the_role(project_root: Path) -> None:
    service = _backend(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    service.store.bind_main_session_role(session_id="s-orch", role_set="orchestrator")
    service.update_provider_setting("codex")
    service.compose_skills()
    result = service.get_workflow_status(role_set="orchestrator", session_id="s-orch")
    block = result["subscriptions"]["composition_state"]
    assert block["data"]["persona_skill"] == "openphysics-orchestrator"
    assert "`$openphysics-orchestrator`" in block["summary"]
