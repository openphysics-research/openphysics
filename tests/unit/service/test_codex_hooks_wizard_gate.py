"""The wizard's Codex hook-approval payload, and the gate it exists to open.

Two halves of one decision. The wizard reports where the user stands
(``codex_hooks`` in the wizard-state read: registered, how many handlers are
approved, and whether they are running sequentially meanwhile), and the config
write path refuses to turn sequential dispatch off while the hooks cannot carry
parallel attribution.

The gate sits on ``patch_config_setting``, the sole caller of
``store.patch_config`` — so the human ``POST /settings/patch`` and the user's
accept of a staged agent edit meet it, and an agent's ``set_config`` write of
the setting, which always stages, meets it at the accept. Each is pinned below.
``reset_config_setting`` asks it of the value a reset falls back to, which
``test_config_reset.py`` pins.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_hooks_settings import write_codex_hooks_settings
from openphysics.service import BackendService


def _codex_service(
    project_root: Path, codex_home: Path, *, registered: bool = True
) -> BackendService:
    """A service pinned to Codex with a redirected ``codex_home``.

    Mirrors ``test_hook_firing._codex_service`` so the config read never
    touches the real ``~/.codex``.
    """
    service = BackendService(project_root)
    service.initialize_project()
    if registered:
        write_codex_hooks_settings(codex_home=codex_home)
    service._provider = CodexAdapter(codex_home=codex_home)
    return service


def _claude_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service._provider = ClaudeCodeAdapter()
    return service


def _set_trust(monkeypatch, verdict: str, *, approved: int = 0, total: int = 6) -> None:
    """Pin the adapter's approval read. The reader is covered by
    ``tests/unit/hooks/test_codex_hook_breakdown.py``; these pin what the
    service does with it."""
    monkeypatch.setattr(
        CodexAdapter,
        "hooks_trust_breakdown",
        lambda self: {
            "registered": total > 0,
            "approved": approved,
            "total": total,
            "verdict": verdict,
        },
    )


def _sequential(service: BackendService, on: bool, *, scope: str = "user") -> None:
    """Set ``integration.serial_dispatch`` without going through the gate.

    Writes the **user-global** layer by default, leaving the project scope
    empty, which is the ordinary case: the default is false, and a user who
    turned sequential dispatch on globally is exactly who the gate protects.
    """
    service.store.patch_config("integration.serial_dispatch", on, scope, actor="human")


# --- wizard-state payload ---------------------------------------------------


def test_wizard_state_carries_codex_hooks(project_root: Path, tmp_path: Path) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")

    hooks = service.get_wizard_state()["codex_hooks"]
    assert set(hooks) == {
        "registered",
        "approved",
        "total",
        "verdict",
        "sequential_active",
    }
    # Registered by the fixture, and Codex has recorded no approvals yet.
    assert hooks["registered"] is True
    assert hooks["total"] > 0
    assert hooks["approved"] == 0
    assert hooks["verdict"] == "unknown"


def test_wizard_state_counts_track_the_adapter_read(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    hooks = service.get_wizard_state()["codex_hooks"]
    assert (hooks["approved"], hooks["total"]) == (4, 6)
    assert hooks["verdict"] == "untrusted"
    assert hooks["registered"] is True


@pytest.mark.parametrize("sequential", [True, False])
def test_wizard_state_reports_the_sequential_setting(
    project_root: Path, tmp_path: Path, sequential: bool
) -> None:
    """``sequential_active`` is the effective ``integration.serial_dispatch``:
    the wizard shows the fallback the user is on while approval is pending."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, sequential)

    assert service.get_wizard_state()["codex_hooks"]["sequential_active"] is sequential


def test_wizard_state_omits_codex_hooks_for_non_codex(project_root: Path) -> None:
    """Claude Code's project hooks need no separate approval, so the flow has
    nothing to ask for and the key is absent — not present-and-empty."""
    service = _claude_service(project_root)

    assert "codex_hooks" not in service.get_wizard_state()


def test_wizard_state_reports_unregistered_hooks(project_root: Path, tmp_path: Path) -> None:
    """The state the wizard's Register step exists to move the user out of."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=False)

    hooks = service.get_wizard_state()["codex_hooks"]
    assert hooks["registered"] is False
    assert (hooks["approved"], hooks["total"]) == (0, 0)
    assert hooks["verdict"] == "unknown"


# --- the sequential-mode OFF gate: agent set_config -------------------------


def test_agent_turning_sequential_off_stages_and_the_accept_refuses_while_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Every setting under ``integration`` always stages for an agent, so the
    write is a proposal and the refusal is the accept's."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    result = service.set_config(
        values={"integration.serial_dispatch": False}, actor="agent"
    )

    outcome = result["outcomes"][0]
    assert outcome["path"] == "integration.serial_dispatch"
    assert outcome["status"] == "staged"
    assert service._serial_dispatch_enabled() is True

    accepted = service.resolve_pending_config_edit(accept=True)
    assert accepted["ok"] is False
    [message] = accepted["errors"]
    # The refusal states the standing, the consequence, and the way out.
    assert "4 of 6" in message
    assert "get_brief is refused" in message
    assert "Codex's hooks settings" in message
    # And the setting is untouched, the proposal kept.
    assert service._serial_dispatch_enabled() is True
    assert service.get_pending_config_edit() is not None


def test_agent_rejection_names_registration_when_nothing_is_registered(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """"0 of 0 approved" would be a nonsense standing to report; with no hooks
    registered the refusal says so and points at registering them first."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=False)
    _sequential(service, True)
    _set_trust(monkeypatch, "unknown", approved=0, total=0)

    outcome = service.set_config(
        values={"integration.serial_dispatch": False}, actor="agent"
    )["outcomes"][0]
    assert outcome["status"] == "staged"
    [message] = service.resolve_pending_config_edit(accept=True)["errors"]
    assert "not registered" in message
    assert "0 of 0" not in message


def test_agent_turning_sequential_off_stages_and_the_accept_applies_when_trusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "trusted", approved=6, total=6)

    result = service.set_config(
        values={"integration.serial_dispatch": False}, actor="agent"
    )
    assert result["outcomes"][0]["status"] == "staged"
    assert service._serial_dispatch_enabled() is True

    assert service.resolve_pending_config_edit(accept=True)["ok"] is True
    assert service._serial_dispatch_enabled() is False


def test_agent_off_over_a_project_override_stages_before_it_can_be_gated(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Where the *user* turned sequential dispatch on in this project, an agent's
    OFF write is an edit to their setting, so the pre-existing staging gate takes
    it first and the trust gate is never consulted. The write still cannot land
    unapproved — it meets the gate at the accept instead."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True, scope="project")
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    result = service.set_config(
        values={"integration.serial_dispatch": False}, actor="agent"
    )
    assert result["outcomes"][0]["status"] == "staged"
    assert service._serial_dispatch_enabled() is True

    accepted = service.resolve_pending_config_edit(accept=True)
    assert accepted["ok"] is False
    assert any("4 of 6" in error for error in accepted["errors"])
    assert service._serial_dispatch_enabled() is True


def test_turning_sequential_on_is_never_gated(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Going sequential is the mitigation, not the risk."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, False)
    _set_trust(monkeypatch, "untrusted", approved=0, total=6)

    service.patch_config_setting(path="integration.serial_dispatch", value=True)
    assert service._serial_dispatch_enabled() is True


def test_an_already_off_write_is_not_gated(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The gate is on the transition, not the value: re-writing false over false
    changes no behavior, so refusing it would only block a harmless no-op."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, False)
    _set_trust(monkeypatch, "untrusted", approved=0, total=6)

    service.patch_config_setting(path="integration.serial_dispatch", value=False)
    assert service._serial_dispatch_enabled() is False


def test_non_codex_provider_is_never_gated(project_root: Path) -> None:
    """Claude Code does not depend on the Codex hook for attribution."""
    service = _claude_service(project_root)
    _sequential(service, True)

    service.patch_config_setting(path="integration.serial_dispatch", value=False)
    assert service._serial_dispatch_enabled() is False


def test_other_paths_are_not_gated(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=0, total=6)

    service.patch_config_setting(path="integration.transcript_reading", value=False)
    assert service.get_settings()["integration"]["transcript_reading"] is False


def test_a_dotted_path_variant_cannot_walk_past_the_gate(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """``_split_config_path`` drops empty segments, so ``.integration.…``
    resolves to the same leaf downstream; the gate must normalize before it
    compares, or the refusal is one leading dot away from bypassed."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=0, total=6)

    with pytest.raises(ValidationError, match="cannot be turned off"):
        service.patch_config_setting(
            path=".integration.serial_dispatch", value=False
        )
    assert service._serial_dispatch_enabled() is True


# --- the gate on the human route -------------------------------------------


def test_human_patch_off_raises_the_error_envelope(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """``POST /settings/patch`` splats straight into ``patch_config_setting``;
    the daemon turns a ``ValidationError`` into its 400 envelope."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    with pytest.raises(ValidationError) as excinfo:
        service.patch_config_setting(
            path="integration.serial_dispatch", value=False, actor="human"
        )
    assert "4 of 6" in str(excinfo.value)
    assert service._serial_dispatch_enabled() is True


def test_human_patch_off_applies_when_trusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "trusted", approved=6, total=6)

    service.patch_config_setting(
        path="integration.serial_dispatch", value=False, actor="human"
    )
    assert service._serial_dispatch_enabled() is False


def test_a_group_holding_sequential_off_meets_the_gate_on_the_human_route(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """A mapping for ``integration`` is the writing of its settings, so its
    ``serial_dispatch`` meets the gate the dotted path meets, and the refusal
    refuses the whole write."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    with pytest.raises(ValidationError) as excinfo:
        service.patch_config_setting(
            path="integration",
            value={"transcript_reading": False, "serial_dispatch": False},
            actor="human",
        )
    assert "4 of 6" in str(excinfo.value)
    integration = service.get_settings()["integration"]
    assert integration["serial_dispatch"] is True
    assert integration["transcript_reading"] is True


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize(
    "value",
    [
        {"serial_dispatch": False},
        {"transcript_reading": False, "serial_dispatch": False},
    ],
    ids=["one setting", "two settings"],
)
def test_a_persons_group_holding_sequential_off_meets_the_gate_at_either_scope(
    project_root: Path, tmp_path: Path, monkeypatch, scope: str, value: dict
) -> None:
    """A group that names one setting is a group like any other: its
    ``serial_dispatch`` meets the gate the dotted path meets, and nothing is
    written."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    with pytest.raises(ValidationError, match="cannot be turned off"):
        service.patch_config_setting(
            path="integration", value=value, scope=scope, actor="human"
        )
    integration = service.get_settings()["integration"]
    assert integration["serial_dispatch"] is True
    assert integration["transcript_reading"] is True


# --- the gate on the staged-accept path -------------------------------------


def test_accepting_a_staged_group_holding_sequential_off_refuses_while_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The accept's dry-run judges the settings of a staged group, so the gate
    is met there too, with nothing written and the edit kept."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    service.store.stage_config_edit(
        {
            "digester": {"notes_enabled": False},
            "integration": {"serial_dispatch": False},
        },
        actor="agent",
    )
    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is False
    assert any("4 of 6" in error for error in result["errors"])
    assert service._serial_dispatch_enabled() is True
    assert service.get_settings()["digester"]["notes_enabled"] is True
    assert service.get_pending_config_edit() is not None


def test_accepting_a_staged_off_edit_refuses_while_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """An agent edit staged before approval, accepted after: the click is the
    user's decision to apply, but the gate is about whether the write is safe,
    not who asked for it. Accept returns the refusal with nothing written and
    the patch still standing, so approving the hooks and re-accepting works."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    service.store.stage_config_edit(
        {"integration.serial_dispatch": False}, actor="agent"
    )
    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is False
    assert any("4 of 6" in error for error in result["errors"])
    assert service._serial_dispatch_enabled() is True
    # The patch survives, so the user can retry it once the hooks are approved.
    assert service.get_pending_config_edit() is not None


def test_a_refused_staged_path_withholds_the_whole_patch(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Accept is all-or-nothing on the config side. A refusal found mid-loop
    would have already written the paths ahead of it, leaving the user a
    half-applied proposal that Reject could not undo."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "untrusted", approved=4, total=6)

    # `allow_adhoc_dependencies` defaults true, so staging false is a real change
    # and its survival proves nothing was written.
    service.store.stage_config_edit(
        {
            "integration.allow_adhoc_dependencies": False,
            "integration.serial_dispatch": False,
        },
        actor="agent",
    )
    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is False
    settings = service.get_settings()
    assert settings["integration"]["serial_dispatch"] is True
    assert settings["integration"]["allow_adhoc_dependencies"] is True


def test_accepting_a_staged_off_edit_applies_when_trusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    _sequential(service, True)
    _set_trust(monkeypatch, "trusted", approved=6, total=6)

    service.store.stage_config_edit(
        {"integration.serial_dispatch": False}, actor="agent"
    )
    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is True
    assert service._serial_dispatch_enabled() is False
    assert service.get_pending_config_edit() is None
