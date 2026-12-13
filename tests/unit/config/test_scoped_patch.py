"""Generic scoped config-patch endpoint (dep #87). The user-global layer is
redirected to a scratch file by the autouse ``_isolate_global_config`` fixture."""

import json

import pytest

from openphysics.errors import ValidationError
from openphysics.project import DEFAULT_CONFIG
from openphysics.service import BackendService


def test_scoped_patch_closes_write_gaps_and_resolves_provenance(project_root):
    service = BackendService(project_root)
    service.initialize_project()

    # the four #87 write-gaps (no prior endpoint) are now writable at project scope
    service.patch_config_setting(path="summaries.flagged_display_cap", value=3, scope="project")
    service.patch_config_setting(path="logging.profile", value="verbose", scope="project")
    service.patch_config_setting(path="curator.poke_when_approved_prenodes_exceeds", value=25, scope="project")
    service.patch_config_setting(path="search_weights", value={"title": 2.0}, scope="project")

    settings = service.get_settings()
    assert settings["summaries"]["flagged_display_cap"] == 3
    assert settings["logging"]["profile"] == "verbose"
    assert settings["curator"]["poke_when_approved_prenodes_exceeds"] == 25
    assert settings["search_weights"] == {"title": 2.0}

    # a user-scope write + the provenance read distinguishes the two scopes
    service.patch_config_setting(path="workflow.max_rounds", value=8, scope="user")
    resolved = service.get_settings_resolved()
    assert resolved["effective"]["workflow"]["max_rounds"] == 8
    assert resolved["provenance"]["workflow.max_rounds"] == "user"
    assert resolved["provenance"]["curator.poke_when_approved_prenodes_exceeds"] == "project"


def test_integration_consent_toggles_patch_at_user_scope(project_root):
    """The integration consent toggles (Settings home / wizard page-1 consent)
    are valid config paths, write at user-global scope, and bool-validate."""
    service = BackendService(project_root)
    service.initialize_project()

    # Default to the behaviour-preserving True before any write; the wizard's
    # "don't ask again" flag defaults False (so the consent zone is shown).
    assert service.get_settings()["integration"]["transcript_reading"] is True
    assert service.get_settings()["integration"]["auto_whitelist_tools"] is True
    assert service.get_settings()["integration"]["suppress_consent_prompt"] is False

    service.patch_config_setting(
        path="integration.transcript_reading", value=False, scope="user"
    )
    service.patch_config_setting(
        path="integration.auto_whitelist_tools", value=False, scope="user"
    )
    service.patch_config_setting(
        path="integration.suppress_consent_prompt", value=True, scope="user"
    )

    resolved = service.get_settings_resolved()
    assert resolved["effective"]["integration"]["transcript_reading"] is False
    assert resolved["effective"]["integration"]["auto_whitelist_tools"] is False
    assert resolved["effective"]["integration"]["suppress_consent_prompt"] is True
    assert resolved["provenance"]["integration.transcript_reading"] == "user"
    assert resolved["provenance"]["integration.auto_whitelist_tools"] == "user"
    assert resolved["provenance"]["integration.suppress_consent_prompt"] == "user"

    with pytest.raises(ValidationError):  # bool-validated like other typed leaves
        service.patch_config_setting(
            path="integration.transcript_reading", value="off", scope="user"
        )


def test_reset_restores_inheritance(project_root):
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(path="curator.poke_when_approved_prenodes_exceeds", value=25, scope="project")
    service.reset_config_setting(path="curator.poke_when_approved_prenodes_exceeds", scope="project")

    assert (
        service.get_settings()["curator"]["poke_when_approved_prenodes_exceeds"]
        == DEFAULT_CONFIG["curator"]["poke_when_approved_prenodes_exceeds"]
    )
    # the override is gone from the sparse project file (inherits again)
    raw = json.loads(service.paths.config_path.read_text(encoding="utf-8"))
    assert "curator" not in raw


def test_patch_validation_rejects_bad_input(project_root):
    service = BackendService(project_root)
    service.initialize_project()

    with pytest.raises(ValidationError):  # enum field, reused wizard validator
        service.patch_config_setting(path="workflow.verdict_threshold", value="BOGUS", scope="project")
    with pytest.raises(ValidationError):  # wrong type for a validated numeric field
        service.patch_config_setting(path="workflow.max_rounds", value="lots", scope="project")
    with pytest.raises(ValidationError):  # negative for a non-negative int (gap field)
        service.patch_config_setting(path="summaries.flagged_display_cap", value=-1, scope="project")
    with pytest.raises(ValidationError):  # unknown path
        service.patch_config_setting(path="does.not.exist", value=1, scope="project")
    with pytest.raises(ValidationError):  # bad enum at user scope too
        service.patch_config_setting(path="provider", value="bogus", scope="user")
    with pytest.raises(ValidationError):  # bad scope
        service.patch_config_setting(path="workflow.max_rounds", value=5, scope="global")


def test_the_daemon_owned_leaves_are_refused_on_both_write_surfaces(project_root):
    """`provider`, `wizard_active`, `staff_seeded_preset`, `staff_memory` and
    `capability_host_screened` are
    the daemon's, and the contract says so without naming a surface.

    The refusal therefore lives in the store, where both routes pass through it:
    the agent's `setting.set_config` and the human `POST /settings/patch`.
    `provider` is the one this closes — an agent's write applied outright on a
    project initialized on the install default, moving the harness with none of
    the switch a harness change is.
    """
    service = BackendService(project_root)
    service.initialize_project()

    for path, value in (
        ("provider", "codex"),
        ("wizard_active", False),
        ("staff_seeded_preset", "custom"),
        ("staff_memory", {}),
        ("capability_host_screened", True),
    ):
        outcome = service.set_config(values={path: value}, actor="agent")["outcomes"][0]
        assert outcome["status"] == "rejected", (path, outcome)
        with pytest.raises(ValidationError):
            service.patch_config_setting(path=path, value=value, actor="human")

    assert service.get_settings()["provider"] == "claude_code"
    assert service.get_settings()["wizard_active"] is True


def test_the_provider_refusal_names_the_switch_route(project_root):
    service = BackendService(project_root)
    service.initialize_project()
    outcome = service.set_config(values={"provider": "codex"}, actor="agent")["outcomes"][0]
    assert "POST /settings/provider" in outcome["message"]


def test_the_daemon_owned_leaves_are_refused_on_the_reset_surface_too(project_root):
    """Clearing an override is a write.

    `POST /settings/reset` — and the CLI `openphysics settings reset <path>`
    that posts to it — routes through `store.reset_config`, which runs no value
    validation because it writes no value. Without its own refusal,
    `openphysics settings reset provider` moved the project onto another
    harness with none of the retire/configure/restore/compose a switch is:
    exactly the hole items 25 and 27 exist to close, through a third door.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.store.update_provider_setting("codex")

    for path in ("provider", "wizard_active", "staff_seeded_preset", "staff_memory", "capability_host_screened"):
        for scope in ("project", "user"):
            with pytest.raises(ValidationError):
                service.reset_config_setting(path=path, scope=scope)

    assert service.get_settings()["provider"] == "codex"
    assert service.get_settings()["wizard_active"] is True
    # An ordinary leaf still resets.
    service.patch_config_setting(path="workflow.max_rounds", value=9)
    service.reset_config_setting(path="workflow.max_rounds")
    assert service.get_settings()["workflow"]["max_rounds"] != 9


def test_reset_refuses_a_structured_root_the_same_way_a_patch_does(project_root):
    """The sibling of the daemon-owned hole, found by closing it.

    `staff` carries semantic validation that lives in its dedicated setters;
    `_validate_config_value` refuses a generic patch of the roster, and the
    reset refuses it too. `reset_config` reverts a path to `DEFAULT_CONFIG`
    and ran none of it, so `openphysics settings reset staff` silently
    replaced the user's roster with the shipped default — valid by
    construction, which is exactly why nothing downstream noticed.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_staff_setting({"calculator": {"model": "claude-opus-5"}})
    before = service.get_settings()["staff"]

    for scope in ("project", "user"):
        with pytest.raises(ValidationError):
            service.reset_config_setting(path="staff", scope=scope)

    assert service.get_settings()["staff"] == before


def test_the_daemon_write_bypass_is_scoped_to_the_leaves_it_names(project_root):
    """The bypass carries the daemon's own write of a leaf it owns. A caller
    reaching for it to write an ordinary path is a wiring bug, and fails where
    it is written rather than quietly writing."""
    service = BackendService(project_root)
    service.initialize_project()

    with pytest.raises(ValidationError) as refusal:
        service.patch_config_setting(
            path="workflow.max_rounds", value=4, daemon_owned_write=True
        )
    assert "wiring bug" in str(refusal.value)

    # And the four it does name still go through, which is how the daemon
    # finishes the wizard and stamps the seeding guard.
    service.patch_config_setting(
        path="wizard_active", value=False, actor="human", daemon_owned_write=True
    )
    assert service.get_settings()["wizard_active"] is False


def test_the_daemons_own_provider_write_is_unaffected(project_root):
    """`store.update_provider_setting` does not go through the generic
    validation, so `POST /settings/provider` and the CLI that posts to it keep
    working."""
    service = BackendService(project_root)
    service.initialize_project()
    assert service.store.update_provider_setting("codex")["provider"] == "codex"
