"""Contract test: ``GET /readiness`` rows match ``daemon-api-contract.md``.

The contract (``daemon-api-contract.md`` §`GET /readiness`)
locks the per-row shape to ``id`` / ``label`` / ``status`` / ``severity``
/ ``message`` / ``setup_action_id`` / ``remedy``, every row carrying all
seven (``setup_action_id`` and ``remedy`` null where the check has none),
with status ∈ {``ready``, ``warning``, ``blocking``, ``unknown``} and
severity ∈
{``info``, ``warning``, ``error``}. It also lists ``project``, ``skills``,
``provider_settings``, and ``capabilities`` as common check ids the
service must produce. This test pins both contracts on a freshly-init
project so any drift fails fast rather than silently degrading the
extension's readiness rendering.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.providers.codex_paths import (
    project_codex_config_path,
    resolve_codex_paths,
)
from openphysics.service import BackendService
from openphysics.skills.compose_coordinator import ComposeOutcome


_VALID_STATUSES = {"ready", "warning", "blocking", "unknown"}
_VALID_SEVERITIES = {"info", "warning", "error"}
def test_readiness_rows_match_contract_field_shape(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    payload = service.readiness()

    assert "checks" in payload
    assert isinstance(payload["checks"], list) and payload["checks"], (
        "Initialized project must emit at least one readiness row."
    )
    for row in payload["checks"]:
        assert isinstance(row, dict)
        assert "id" in row, f"Row missing 'id' field: {row!r}"
        assert "label" in row
        assert "status" in row
        assert "severity" in row
        assert "message" in row
        assert {"setup_action_id", "remedy"} <= row.keys(), (
            f"Row {row['id']!r} lacks setup_action_id or remedy: {row!r}"
        )
        # Legacy fields must not appear (the daemon contract supersedes).
        assert "check_id" not in row, (
            f"Legacy 'check_id' field leaked into readiness row {row['id']!r}."
        )
        assert "blocks" not in row, (
            f"Legacy 'blocks' field leaked into readiness row {row['id']!r}."
        )
        assert row["status"] in _VALID_STATUSES, (
            f"Row {row['id']!r} has out-of-contract status {row['status']!r}."
        )
        assert row["severity"] in _VALID_SEVERITIES, (
            f"Row {row['id']!r} has out-of-contract severity {row['severity']!r}."
        )


def test_readiness_envelope_includes_common_check_ids(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    payload = service.readiness()
    ids = {row["id"] for row in payload["checks"]}

    # The four contract-listed common check ids
    # (`daemon-api-contract.md` §`GET /readiness` Common check ids).
    assert "project" in ids
    assert "skills" in ids
    assert "provider_settings" in ids
    # `capabilities` is satisfied collectively by per-capability rows
    # (each `capability_*` id). At minimum we expect at least one
    # `capability_*` row from the registry.
    assert any(cid.startswith("capability_") for cid in ids), (
        f"No capability_* rows present in readiness checks: {ids!r}"
    )


def test_overall_status_is_contract_enum(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    payload = service.readiness()
    assert payload["overall_status"] in _VALID_STATUSES


def test_setup_actions_match_contract_shape(project_root: Path) -> None:
    """``setup_actions`` items must use the documented shape:
    ``id`` (provider-qualified), ``label``, ``provider``,
    ``requires_confirmation`` and ``description`` per
    ``daemon-api-contract.md`` §`GET /readiness` example payload. The legacy
    ``action_id`` field must not appear.
    """
    service = BackendService(project_root)
    service.initialize_project()
    payload = service.readiness()

    setup_actions = payload.get("setup_actions", [])
    provider_name = payload.get("provider")
    assert isinstance(setup_actions, list)
    for action in setup_actions:
        assert isinstance(action, dict)
        assert "id" in action
        assert "label" in action
        assert "provider" in action
        assert "requires_confirmation" in action
        assert isinstance(action.get("description"), str) and action["description"]
        # Legacy fields must be gone.
        assert "action_id" not in action, (
            f"Legacy 'action_id' field leaked into setup-action {action!r}."
        )
        # ``id`` is provider-qualified.
        assert action["id"].startswith(f"{action['provider']}."), (
            f"Setup-action id {action['id']!r} is not qualified with "
            f"provider {action['provider']!r}."
        )
        assert action["provider"] == provider_name


def _mutate_staffing(service: BackendService) -> None:
    """Make the persisted manifest genuinely stale (effort on the main slot)."""
    config = service.get_settings()
    config["staff"][0]["effort"] = "high"
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")


def test_skills_readiness_reconciles_stale_manifest(project_root: Path) -> None:
    """Per ``daemon-api-contract.md`` §"Common check ids" the ``skills`` row
    verifies rendered bundles/manifests match current source, staff, provider,
    settings, and capability hashes, and reads ``warning`` and *recomposing*
    while the compose seam has a pass pending or running.

    Readiness reconciles a stale manifest by *requesting* a pass on that seam
    (``_reconcile_stale_composition``) rather than composing inside the read.
    So after a staffing mutation the row reads recomposing, and once the pass
    has landed it reads ``ready`` **because the persisted manifest was actually
    refreshed** — asserted here against the persisted stale-check hash, not
    against the row's own status alone.

    The companion regression (``ready`` must never be reported over a manifest
    that is still stale) is pinned by
    ``test_skills_readiness_reports_stale_when_recompose_fails``.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()

    # Sanity: fresh post-compose readiness is ``ready``.
    pre = service.readiness()
    skills_pre = next(row for row in pre["checks"] if row["id"] == "skills")
    assert skills_pre["status"] == "ready", (
        f"Right after compose, skills must be ready; got {skills_pre!r}"
    )

    _mutate_staffing(service)
    stale_hash = service._readiness_compose_signals()["latest_manifest_hash"]

    # Hold the seam's unwaited owner instead of spawning it, so the read runs
    # while the pass it demanded is still outstanding — which is what a real
    # readiness call meets.
    owners: list = []
    service.compose_coordinator._spawn = lambda target, name: owners.append(target)

    post = service.readiness()
    skills_post = next(row for row in post["checks"] if row["id"] == "skills")
    assert skills_post["status"] == "warning", (
        f"While the seam has the pass, the row states it. Got "
        f"status={skills_post['status']!r}, message={skills_post['message']!r}"
    )
    assert "being recomposed" in skills_post["message"]
    assert len(owners) == 1, "the readiness read demanded exactly one pass"

    # Run it. The row is then ready because the manifest moved, not because
    # the check stopped looking.
    owners[0]()
    settled = service.readiness()
    skills_settled = next(row for row in settled["checks"] if row["id"] == "skills")
    assert skills_settled["status"] == "ready", skills_settled.get("message")
    signals = service._readiness_compose_signals()
    assert signals["latest_manifest_hash"] != stale_hash
    assert signals["latest_manifest_hash"] == signals["current_hash"]


def test_skills_readiness_reports_stale_when_recompose_fails(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for the original agent-report claim: ``skills`` readiness
    reported ``ready`` even when the persisted manifest's stale-check hash no
    longer matched current inputs. A mismatch no pass is closing must still
    surface as ``warning``, naming the modification after the recompose.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    _mutate_staffing(service)

    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: ComposeOutcome(status="suppressed"),
    )

    post = service.readiness()
    skills_post = next(row for row in post["checks"] if row["id"] == "skills")
    assert skills_post["status"] == "warning", (
        f"A stale manifest no pass is closing must surface as a "
        f"warning (per `architecture.md` §\"Stale-check inputs\" + "
        f"`daemon-api-contract.md` §\"Common check ids\"). Got "
        f"status={skills_post['status']!r}, message={skills_post['message']!r}"
    )
    assert "modified after automatic recompose" in skills_post["message"]


def test_provider_settings_readiness_flags_visibility_incompatibility(
    project_root: Path,
) -> None:
    """Regression: ``provider_settings`` previously only checked
    ``resolve_model_effort``. Per the contract it must also verify
    provider-compatible visibility requests, calling
    ``provider.resolve_instruction_visibility(...)`` per current bundle.
    Stub the adapter to return ``unsupported`` for every bundle and
    confirm the readiness row degrades to ``warning``.
    """
    service = BackendService(project_root)
    service.initialize_project()

    def _all_unsupported(visibility_request):
        return {
            "status": "unsupported",
            "bundle_id": getattr(visibility_request, "bundle_id", None),
            "notes": [],
        }

    service.provider.resolve_instruction_visibility = _all_unsupported  # type: ignore[assignment]

    payload = service.readiness()
    row = next(c for c in payload["checks"] if c["id"] == "provider_settings")
    assert row["status"] == "warning", (
        f"With every bundle's visibility resolved as 'unsupported' the "
        f"provider_settings row must warn; got {row!r}"
    )
    assert "visibility" in row["message"].lower()


def test_setup_action_id_references_use_qualified_form(
    project_root: Path, tmp_path: Path
) -> None:
    """``ReadyCheck.setup_action_id`` must match the qualified id used in the
    ``setup_actions`` list, or the extension can't locate the setup action a
    row points at.

    A freshly-init project routes cleanly and emits no setup_action_id row, so
    asserting the invariant over the default envelope is vacuous (the loop body
    never runs). Drive the real not-routed codex state — an empty codex home has
    no openphysics MCP entry, so ``mcp_routing`` blocks and carries
    ``setup_action_id=codex.fix_mcp_routing`` (cf.
    ``test_codex_readiness_and_fix_mcp_routing``) — so the invariant is checked
    against a real setup_action_id-bearing row.
    """
    service = BackendService(project_root)
    service.initialize_project()

    if not hasattr(service.provider, "codex_paths"):
        pytest.skip("default provider is not codex; this routing invariant is codex-specific")
    # Repoint the codex provider at an empty home (no config.toml → no routing)
    # so readiness emits a genuine setup_action_id-bearing row.
    service.provider.codex_paths = resolve_codex_paths(
        codex_home=tmp_path / "codex_home_no_routing"
    )
    # Per-project routing now lives in <root>/.codex/config.toml; remove it too so
    # the provider is genuinely not-routed (a present project entry would serve
    # routing and emit no setup_action_id row).
    project_codex_config_path(project_root).unlink(missing_ok=True)

    payload = service.readiness()
    setup_action_ids = {action["id"] for action in payload.get("setup_actions", [])}

    rows_with_action = [
        row for row in payload["checks"] if row.get("setup_action_id") is not None
    ]
    assert rows_with_action, (
        "expected a setup_action_id-bearing readiness row in the not-routed "
        "codex state; without one this invariant is vacuous"
    )
    for row in rows_with_action:
        ref = row["setup_action_id"]
        assert ref in setup_action_ids, (
            f"ReadyCheck {row['id']!r} references setup_action_id={ref!r} "
            f"which is not in the payload's setup_actions list "
            f"({sorted(setup_action_ids)})."
        )


def test_every_provider_names_setup_actions_it_declares_for_init() -> None:
    """``initial_setup_action_ids`` is the gate ``daemon-api-contract.md``
    § `GET /readiness` describes: project initialization runs the actions a
    provider names there and no others.

    Every named id must be one the provider actually declares — an id that
    matches nothing would leave a harness unwired at init with nothing to say
    so — in the provider-qualified form the init loops compare against. Naming
    none is the protocol's own default (`providers/base.py`) and is what a
    provider with nothing to wire unattended returns.
    """
    from openphysics.providers.registry import provider_adapter_classes

    for name, adapter_cls in provider_adapter_classes().items():
        adapter = adapter_cls()
        declared = {action.id for action in adapter.setup_actions()}
        at_init = adapter.initial_setup_action_ids()
        assert set(at_init) <= declared, (
            f"{name} names {sorted(set(at_init) - declared)} for init, "
            f"which it does not declare: {sorted(declared)}"
        )
        for action_id in at_init:
            assert action_id.startswith(f"{name}."), (
                f"{name} names the unqualified setup-action id {action_id!r}"
            )


def test_provider_settings_flags_an_invalid_staffing_value(project_root: Path) -> None:
    """The half that was dead: a role whose value the harness cannot read.

    It used to key on an ``error`` key no adapter has ever set, so the `invalid`
    grades stage 3 landed reached no row. It reads the graded statuses now.
    """
    service = BackendService(project_root)
    service.initialize_project()

    def _one_invalid(staff):
        return {
            "u1": {
                "slot": "subagent",
                "roles": ["calculator"],
                "model": {
                    "requested": "sonnet",
                    "status": "invalid",
                    "note": "a bare id names a provider with no model.",
                },
                "effort": {"requested": None, "status": "unsupported", "note": ""},
            }
        }

    service.provider.resolve_model_effort = _one_invalid  # type: ignore[assignment]
    row = next(
        c for c in service.readiness()["checks"] if c["id"] == "provider_settings"
    )
    assert row["status"] == "warning"
    assert "1 staffing row(s) carry a value Claude Code cannot use" in row["message"]
    assert "calculator=sonnet" in row["message"]
    assert "Settings → Staffing" in row["message"]


def test_provider_settings_stays_ready_for_unsupported_and_advisory(
    project_root: Path,
) -> None:
    """`unsupported` and `advisory_only` are standing properties of the harness,
    not something a user can fix.

    OpenCode grades effort `unsupported` for every role unconditionally, even
    where no effort was requested, so raising the row for it would put a
    permanent warning naming every role on every OpenCode project.
    """
    service = BackendService(project_root)
    service.initialize_project()

    def _no_invalid(staff):
        return {
            "u1": {
                "slot": "subagent",
                "roles": ["calculator"],
                "model": {"requested": "x", "status": "advisory_only", "note": ""},
                "effort": {"requested": "high", "status": "unsupported", "note": ""},
            }
        }

    service.provider.resolve_model_effort = _no_invalid  # type: ignore[assignment]
    row = next(
        c for c in service.readiness()["checks"] if c["id"] == "provider_settings"
    )
    assert row["status"] == "ready", row


def test_provider_settings_tolerates_the_base_default_entry_shape(
    project_root: Path,
) -> None:
    """An adapter that has not overridden ``resolve_model_effort`` emits entries
    carrying only ``model`` and ``effort`` — no ``slot``, no ``roles``."""
    service = BackendService(project_root)
    service.initialize_project()

    def _base_shape(staff):
        return {
            "uid-1": {
                "model": {"requested": "x", "status": "invalid", "note": ""},
                "effort": {"requested": None, "status": "advisory_only", "note": ""},
            }
        }

    service.provider.resolve_model_effort = _base_shape  # type: ignore[assignment]
    row = next(
        c for c in service.readiness()["checks"] if c["id"] == "provider_settings"
    )
    assert row["status"] == "warning"
    assert "uid-1=x" in row["message"]


def test_a_successful_restore_leaves_no_row(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("codex")
    row = next(
        c for c in service.readiness()["checks"] if c["id"] == "provider_settings"
    )
    assert row["status"] == "ready", row


def test_invalid_saved_staffing_refuses_the_whole_provider_switch(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.update_staff_memory("codex", {"calculator": {"model": "gpt-6-astra", "effort": 5}})
    before = service.paths.config_path.read_bytes()
    client = TestClient(create_app(service=service))

    reply = client.post("/settings/provider", json={"provider": "codex"})

    assert reply.status_code == 400
    assert "effort must be a string or null" in reply.json()["detail"]
    assert service.paths.config_path.read_bytes() == before


@pytest.mark.parametrize("provider", ["claude_code", "codex", "opencode"])
def test_every_setup_action_is_served_with_its_description_on_both_routes(
    project_root: Path, provider: str
) -> None:
    """``GET /readiness`` and ``GET /provider/capabilities`` serve each action
    the adapter offers with ``description``, what running it changes."""
    service = BackendService(project_root)
    service.paths.update_config(lambda config: {**config, "provider": provider})
    service.invalidate_runtime_state("provider", "transcripts")
    service.initialize_project()
    declared = {action.id: action.description for action in service.provider.setup_actions()}
    assert declared and all(isinstance(text, str) and text for text in declared.values())
    for payload in (service.readiness(), service.provider_capabilities()):
        served = {action["id"]: action.get("description") for action in payload["setup_actions"]}
        assert served == declared
