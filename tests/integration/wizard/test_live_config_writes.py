"""``setting.set_config``: the Assistant's live project-settings write.

There is no draft. What the Assistant writes lands in ``config.json``
immediately, exactly as the user's own typing does — but a knob the user has
already set, and a setting that always stages, stages for their approval
instead of applying. This replaces the retired ``wizard.propose_fields`` / ``wizard.get_draft`` /
``wizard.set_capability`` surface.

Not phase-gated: a main agent reads its bundle once per session, so an
``applies_when`` sub-phase gate would not re-fire mid-session.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp.setting_tools import setting_get_config, setting_set_config
from openphysics.service import BackendService


def _backend(project_root) -> BackendService:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend


def test_capability_write_touches_one_flag_and_leaves_siblings(project_root) -> None:
    backend = _backend(project_root)
    caps_before = backend.paths.load_config()["capabilities"]
    assert caps_before["literature"]["enabled"] is True
    assert caps_before["mathematica"]["enabled"] is True

    setting_set_config(backend, values={"capabilities.literature.enabled": False})

    caps_after = backend.paths.load_config()["capabilities"]
    assert caps_after["literature"]["enabled"] is False
    # A write names the settings it changes: a partial map would wipe the
    # siblings it omits, so a mapping is taken apart into its settings.
    assert caps_after["mathematica"]["enabled"] is True


def test_unknown_path_is_rejected_without_blocking_the_batch(project_root) -> None:
    backend = _backend(project_root)
    out = setting_set_config(
        backend,
        values={"not.a.setting": True, "capabilities.mathematica.enabled": False},
    )
    assert "not.a.setting" in out
    # The valid path still applied — config leaves are independent, so one
    # rejection does not roll back its siblings.
    assert backend.paths.load_config()["capabilities"]["mathematica"]["enabled"] is False


def test_staff_takes_only_a_member_patch_and_never_applies(project_root) -> None:
    """`staff` never reaches the generic writer: the agent path takes a member
    patch (role-set key → model/effort/enabled) that always stages, so a bare
    roster write — the shape that could leave no Orchestrator on any main — is
    refused naming the patch shape, and a valid patch changes nothing until
    the user accepts."""
    backend = _backend(project_root)
    before = backend.paths.load_config()["staff"]
    out = setting_set_config(backend, values={"staff": []})
    assert "keyed by subagent member role-set key" in out
    assert backend.paths.load_config()["staff"] == before
    out = setting_set_config(backend, values={"staff": {"calculator": {"model": "haiku"}}})
    assert "Staged" in out
    assert backend.paths.load_config()["staff"] == before


def test_first_write_applies_and_a_later_one_stages(project_root) -> None:
    backend = _backend(project_root)
    path = "curator.poke_when_approved_prenodes_exceeds"
    # Still at its default: the agent's write is creation and applies.
    setting_set_config(backend, values={path: 6})
    assert backend.paths.load_config()["curator"]["poke_when_approved_prenodes_exceeds"] == 6
    # Now user-owned: a further agent write stages rather than applying.
    out = setting_set_config(backend, values={path: 9})
    assert "Staged" in out
    assert backend.paths.load_config()["curator"]["poke_when_approved_prenodes_exceeds"] == 6
    assert backend.store.get_pending_config_edit()["fields"] == {path: 9}


def test_a_human_decision_equal_to_the_default_still_stages(project_root) -> None:
    """The gate must see a user decision that leaves no override (C101).

    ``_write_config_unlocked`` persists ``deep_diff(config, below)``, so a value
    the user deliberately set *equal to its default* vanishes from the sparse
    project layer — indistinguishable from a knob nobody touched. The change log
    records the act itself, so the gate reads that too and the agent's write
    goes to the user instead of overwriting them silently.
    """
    backend = _backend(project_root)
    path = "capabilities.literature.enabled"
    default = backend.paths.load_config()["capabilities"]["literature"]["enabled"]
    assert default is True

    backend.patch_config_setting(path=path, value=default, actor="human")
    # The decision left no residue in the override set — the gap this closes.
    overrides = backend.paths._read_project_overrides()
    assert "enabled" not in overrides.get("capabilities", {}).get("literature", {})
    assert backend.store.config_update_gate(path) == "stage"

    out = setting_set_config(backend, values={path: False})
    assert "Staged" in out
    assert backend.paths.load_config()["capabilities"]["literature"]["enabled"] is True
    assert backend.store.get_pending_config_edit()["fields"] == {path: False}


def test_a_human_reset_to_the_inherited_value_stages(project_root) -> None:
    """A reset is the same decision stated the other way — "this knob tracks the
    default" — and it clears the override, so only the log carries it."""
    backend = _backend(project_root)
    backend.patch_config_setting(path="workflow.max_rounds", value=7, actor="human")
    backend.store.reset_config("workflow.max_rounds", actor="human")
    assert "max_rounds" not in backend.paths._read_project_overrides().get("workflow", {})

    assert backend.store.config_update_gate("workflow.max_rounds") == "stage"
    out = setting_set_config(backend, values={"workflow.max_rounds": 9})
    assert "Staged" in out


def test_a_user_scope_decision_does_not_gate_the_project_layer(project_root) -> None:
    """Both gate signals describe the **project** layer, which is where an agent
    write lands. A user-global decision is a different layer — and the change log
    is per-project, so it could only ever see the user-scope writes this project's
    daemon happened to serve. Gating on it would make the outcome depend on where
    the user was sitting when they set a global knob.

    (The suite's autouse ``_isolate_global_config`` fixture points the user layer
    at a scratch file, so this writes nothing to the developer's own config.)"""
    backend = _backend(project_root)
    path = "curator.poke_when_approved_prenodes_exceeds"
    backend.store.patch_config(path, 7, "user", actor="human")
    # The row is here — the write went through this project's daemon — but its
    # operation names the layer, so the gate can tell the two apart.
    rows = [
        row
        for row in backend.store.get_change_log(limit=200, target_kinds=["config"])
        if row.target_id == path
    ]
    assert [row.operation for row in rows] == ["update_user_scope"]

    assert backend.store.config_update_gate(path) == "apply"
    setting_set_config(backend, values={path: 9})
    assert backend.paths.load_config()["curator"]["poke_when_approved_prenodes_exceeds"] == 9


def test_an_agent_write_alone_does_not_make_the_log_gate(project_root) -> None:
    """The log arm keys on *human* writes. An agent's own first write applies and
    is gated thereafter by the override it left, not by its own log row — so a
    path the agent set and then reset is creation again, as before."""
    backend = _backend(project_root)
    path = "curator.poke_when_approved_prenodes_exceeds"
    setting_set_config(backend, values={path: 6})
    assert backend.store.config_update_gate(path) == "stage"  # the override
    backend.store.reset_config(path, actor="agent")
    assert backend.store.config_update_gate(path) == "apply"


def test_get_config_reads_named_paths_and_reports_unknown(project_root) -> None:
    backend = _backend(project_root)
    out = setting_get_config(
        backend, paths=["workflow.max_rounds", "wizard_active", "bogus.path"]
    )
    assert "workflow.max_rounds" in out
    assert "wizard_active" in out
    assert "bogus.path" in out  # listed as unknown, not silently dropped


def test_refused_paths_cannot_be_reached_by_a_differently_spelled_path(
    project_root,
) -> None:
    """`_split_config_path` drops empty segments, so `.staff` and `staff.` both
    resolve to `staff`. Matching against the raw string would let a leading or
    trailing dot walk past the staffing treatment into an unvalidated
    whole-map write — which wiped the roster down to a single member with no
    Orchestrator. Every spelling gets the patch validator; `wizard_active`
    keeps its refusal."""
    backend = _backend(project_root)
    before = backend.paths.load_config()["staff"]
    for spelling in (".staff", "staff.", "staff", "..staff.."):
        out = setting_set_config(backend, values={spelling: []})
        assert "keyed by subagent member role-set key" in out, spelling
    assert backend.paths.load_config()["staff"] == before
    for spelling in (".wizard_active", "wizard_active."):
        out = setting_set_config(backend, values={spelling: False})
        assert "Finish Setup" in out, spelling


def test_the_store_refuses_a_whole_roster_and_takes_capabilities_apart(
    project_root,
) -> None:
    """Defence in depth: the roster's refusal cannot live only in the agent tool,
    because the danger (skipping `_validate_main_staffing`) is in the store. The
    human `POST /settings/patch` route reaches the same writer. `capabilities`
    is a group there: a mapping writes its settings, and a value that is no
    mapping is refused."""
    backend = _backend(project_root)
    with pytest.raises(ValidationError):
        backend.store.patch_config("staff", [])

    before = backend.paths.load_config()["capabilities"]
    backend.store.patch_config("capabilities", {"literature": {"enabled": False}})
    capabilities = backend.paths.load_config()["capabilities"]
    assert capabilities["literature"]["enabled"] is False
    assert capabilities["mathematica"] == before["mathematica"]
    with pytest.raises(ValidationError):
        backend.store.patch_config("capabilities", ["python"])


def test_an_agent_cannot_end_bootstrap(project_root) -> None:
    """`wizard_active` is the bootstrap stop condition, not an ordinary knob:
    it gates the once-only Finish-Setup effects and the bootstrap-scoped
    surfaces. Finishing is the user's act."""
    backend = _backend(project_root)
    out = setting_set_config(backend, values={"wizard_active": False})
    assert "Finish Setup" in out
    assert backend.paths.load_config()["wizard_active"] is True


def test_patch_research_question_accepts_short_value_and_refuses_blank(project_root) -> None:
    backend = _backend(project_root)
    backend.patch_config_setting(path="research_question", value="  Why?  ", actor="human")
    assert backend.paths.load_config()["research_question"] == "Why?"

    for value in ("", " \t\n"):
        with pytest.raises(ValidationError, match="research_question must be non-empty"):
            backend.patch_config_setting(path="research_question", value=value, actor="human")
        assert backend.paths.load_config()["research_question"] == "Why?"


def test_accept_applies_all_staged_paths_or_none(project_root) -> None:
    """A staged value can be invalid by the time the user accepts (the stager
    does not validate). Applying in a bare loop wrote the paths ahead of the bad
    one and then raised, leaving config half-changed with the pending row still
    listing everything — and a later Reject would not undo it, breaking reject's
    'config unchanged' contract."""
    backend = _backend(project_root)
    backend.patch_config_setting(
        path="research_question", value="A real research question here", actor="human"
    )
    backend.patch_config_setting(
        path="capabilities.literature.enabled", value=True, actor="human"
    )
    # Sorts before `research_question`, so a bare loop would apply it first.
    backend.store.stage_config_edit(
        {"capabilities.literature.enabled": False, "research_question": ""},
        actor="agent",
    )

    result = backend.resolve_pending_config_edit(accept=True)
    assert result["ok"] is False
    assert any("research_question" in e for e in result["errors"])
    # Nothing applied, and the patch stands so the user can still reject it.
    assert backend.paths.load_config()["capabilities"]["literature"]["enabled"] is True
    assert backend.store.get_pending_config_edit() is not None

    backend.resolve_pending_config_edit(accept=False)
    assert backend.paths.load_config()["capabilities"]["literature"]["enabled"] is True
    assert backend.store.get_pending_config_edit() is None


def test_accept_applies_a_path_whose_value_changed_after_staging(
    project_root,
) -> None:
    """Accept applies every staged path, matching `resolve_target_pending_edit`.

    A value that changed between staging and accept does not withhold the path.
    Withholding it requires reading intent out of a value diff, which cannot
    distinguish a deliberate override from any other write — and the click is
    the decision.
    """
    backend = _backend(project_root)
    backend.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    setting_set_config(backend, values={"workflow.max_rounds": 9})
    backend.patch_config_setting(path="workflow.max_rounds", value=12, actor="human")

    result = backend.resolve_pending_config_edit(accept=True)
    assert result["ok"] is True
    assert backend.paths.load_config()["workflow"]["max_rounds"] == 9
    assert backend.store.get_pending_config_edit() is None


def test_an_ordinary_accept_applies_the_proposal(project_root) -> None:
    """The primary flow. Run repeatedly and without a `sleep`: two successive
    staleness checks (one on timestamps, one on values) each silently discarded
    proposals here, and both passed a single-shot test.
    """
    for _ in range(5):
        backend = _backend(project_root / str(_))
        backend.patch_config_setting(
            path="workflow.max_rounds", value=6, actor="human"
        )
        setting_set_config(backend, values={"workflow.max_rounds": 9})
        result = backend.resolve_pending_config_edit(accept=True)
        assert result["ok"] is True
        assert backend.paths.load_config()["workflow"]["max_rounds"] == 9


def test_accept_applies_every_path_in_a_batch(project_root) -> None:
    """A multi-path proposal lands whole, including a path written since staging."""
    backend = _backend(project_root)
    backend.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    setting_set_config(
        backend,
        values={"workflow.max_rounds": 9, "capabilities.literature.enabled": False},
    )
    backend.patch_config_setting(path="workflow.max_rounds", value=12, actor="human")

    result = backend.resolve_pending_config_edit(accept=True)
    assert result["ok"] is True
    config = backend.paths.load_config()
    assert config["workflow"]["max_rounds"] == 9
    assert config["capabilities"]["literature"]["enabled"] is False


def test_finish_setup_sends_no_fields(project_root) -> None:
    """The wizard's Finish Setup posts only a progress request ID.

    Pins the extension side of the reported failure. `submitStep2` used to post
    ``collectStep2()`` — a read of the webview form — and the route applies
    whatever fields it receives. The form held a copy of the values, so anything
    written after the panel last hydrated (an Assistant write, or the user's own
    edit elsewhere) was overwritten by that stale copy on Finish Setup.

    Asserting on the panel's outgoing payload rather than on the service: the
    service still applies a payload, deliberately, for the CLI single-shot path.
    The wizard sends no project fields.
    """
    panel_source = (
        Path(__file__).resolve().parents[3]
        / "openphysics-extension"
        / "src"
        / "panels"
        / "wizardPanel.ts"
    ).read_text()
    assert "commitWizardStep2({ client_request_id: requestId })" in panel_source
    # The form readers the stale payload was built from are gone with it.
    assert "collectStep2" not in panel_source
    assert "collectCapabilities" not in panel_source


def test_the_reported_sequence_over_the_daemon_routes(project_root) -> None:
    """The full reported sequence, driven through the routes the panel calls.

    Agent applies `conventions`, agent stages a longer version, Finish Setup
    fires with the request ID the panel sends, user accepts. Both entries
    survive. The other guard tests call service methods; this one covers the
    HTTP contract end to end.
    """
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    backend = _backend(project_root)
    client = TestClient(create_app(project_root=project_root))

    setting_set_config(backend, values={"conventions": ["mostly-plus signature"]})
    setting_set_config(
        backend, values={"conventions": ["mostly-plus signature", "hbar=c=1"]}
    )

    reply = client.post("/project/wizard-step2/commit", json={"client_request_id": "finish"})
    assert reply.json()["ok"] is True
    assert backend.paths.load_config()["conventions"] == ["mostly-plus signature"]

    token = client.get("/settings/pending-edit").json()["pending_edit"]["edit_token"]
    assert (
        client.post(
            "/settings/pending-edit", json={"accept": True, "edit_token": token}
        ).status_code
        == 200
    )
    assert backend.paths.load_config()["conventions"] == [
        "mostly-plus signature",
        "hbar=c=1",
    ]


def test_a_stale_commit_payload_still_overwrites_live_values(project_root) -> None:
    """The commit route applies any project fields it receives.

    The route writes whatever fields it receives, so the stale form snapshot the
    old panel posted overwrote values written after the panel last hydrated —
    the reported loss. That behaviour is deliberate and stays, for the CLI
    single-shot path. The wizard sends only the progress request ID.
    Pinning it here keeps the reason the panel-side contract exists visible, and
    catches a merge-instead-of-apply change that would silently make
    `test_finish_setup_sends_no_fields` moot.
    """
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    backend = _backend(project_root)
    client = TestClient(create_app(project_root=project_root))

    setting_set_config(backend, values={"conventions": ["mostly-plus signature"]})

    stale = {
        "research_question": "Investigate flowing couplings in the deep IR.",
        "conventions": "",
    }
    assert client.post("/project/wizard-step2/commit", json=stale).status_code == 200
    assert backend.paths.load_config()["conventions"] == []
