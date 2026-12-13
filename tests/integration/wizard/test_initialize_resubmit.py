"""`POST /project/initialize` on a project that is already initialized, and
the Settings split or joint switch (`daemon-api-contract.md` § Project
Lifecycle, § Settings And Guidance).

The route's configuration writes are one write through
`ProjectPaths.update_config`, which on a project with a database moves the
`settings` and `staffing` revisions where the write changed them, as every
configuration write does. A choice of Assistant and Orchestrator that is the
roster's present shape, over main members that are enabled and that the
composer takes, leaves the roster as it stands; any other is rebuilt as
`rewrite_main_staff` builds it.
"""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import global_config
from openphysics.daemon import create_app
from openphysics.service import BackendService, settings_revision
from openphysics.store._internal import REVISION_KEYS

_SEEDED_MAIN = "00000000-0000-4000-8000-000000000001"
_QUESTION = "What is the entropy of a black hole?"


@pytest.fixture(autouse=True)
def _isolate_initialization_from_host_capability_probes(monkeypatch):
    """These tests cover the route's writes, not host capability screening."""
    screen = BackendService._disable_absent_capabilities
    monkeypatch.setattr(BackendService, "_disable_absent_capabilities", lambda _self: [])
    return screen


def _client(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    return backend, TestClient(create_app(service=backend))


def _submit(http: TestClient, choice: str, **fields: Any) -> dict[str, Any]:
    response = http.post(
        "/project/initialize",
        json={"provider": "claude_code", "assistant_orchestrator": choice, **fields},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("ok", True) is not False, body
    return body


def _revisions(backend: BackendService) -> dict[str, int]:
    snapshot = backend.store.get_revision_snapshot()
    return {key: snapshot[key] for key in ("settings", "staffing")}


def _moved(before: dict[str, int], backend: BackendService) -> dict[str, int]:
    after = _revisions(backend)
    return {key: after[key] - before[key] for key in before}


def _staff(backend: BackendService) -> list[Any]:
    return list(backend.store.load_config()["staff"])


def _mains(backend: BackendService) -> list[dict[str, Any]]:
    return [m for m in _staff(backend) if isinstance(m, dict) and m.get("slot") == "main"]


def _set_roster(backend: BackendService, roster: list[Any]) -> None:
    backend.store.update_staff_roster(lambda _roster: list(roster))


def _with_main_models(backend: BackendService) -> None:
    """A model and an effort on every main member, as the staffing route sets them."""
    _set_roster(
        backend,
        [
            {**m, "model": "opus", "effort": "high"} if m.get("slot") == "main" else m
            for m in _staff(backend)
        ],
    )


_NOTHING = {"settings": 0, "staffing": 0}


# --- the route's writes move the revisions ---------------------------------


def test_a_resubmit_moves_the_revisions_of_what_it_changed_once(project_root: Path) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")

    before = _revisions(backend)
    sse_before = settings_revision(backend)
    _submit(http, "joint", research_question="What is the entropy?")
    assert _moved(before, backend) == {"settings": 1, "staffing": 0}
    assert settings_revision(backend) == sse_before + 1
    config = backend.store.load_config()
    assert (config["research_question"], config["wizard_active"]) == ("What is the entropy?", False)

    before = _revisions(backend)
    _submit(http, "split", research_question="What is the entropy?")
    assert _moved(before, backend) == {"settings": 1, "staffing": 1}
    assert [m["roles"] for m in _mains(backend)] == [["orchestrator"], ["assistant"]]

    before = _revisions(backend)
    _submit(http, "split", research_question="What is the entropy?")
    assert _moved(before, backend) == _NOTHING


def test_a_first_initialization_writes_the_payload_as_before(project_root: Path) -> None:
    """A guard: before the database exists the route writes the file alone."""
    backend, http = _client(project_root)

    _submit(http, "split", research_question=_QUESTION, max_rounds=3)

    config = backend.store.load_config()
    assert (config["research_question"], config["wizard_active"]) == (_QUESTION, False)
    assert config["workflow"]["max_rounds"] == 3
    assert [(m["uid"], m["roles"]) for m in _mains(backend)] == [
        ("main-orchestrator", ["orchestrator"]),
        ("main-assistant", ["assistant"]),
    ]


def test_a_second_submit_over_a_database_with_no_schema_repairs_it(project_root: Path) -> None:
    """A guard: a first initialization that was killed leaves a database with
    no schema; the configuration write passes over the revisions it cannot
    move, and the submit initializes the project."""
    backend, http = _client(project_root)
    backend.paths.ensure_dirs()
    backend.paths.save_config({})
    backend.paths.db_path.write_bytes(b"")
    assert backend.initialized()
    assert http.get("/graph").status_code == 409

    body = _submit(http, "joint", research_question=_QUESTION)

    assert body.get("initialized") is True
    assert http.get("/graph").status_code == 200
    assert set(backend.store.get_revision_snapshot()) == set(REVISION_KEYS)
    assert backend.store.load_config()["research_question"] == _QUESTION


@pytest.mark.skipif(os.name != "posix", reason="uses SIGKILL")
@pytest.mark.parametrize("stop_at", ["schema", "store_created"])
def test_a_resubmit_after_a_killed_first_initialization_runs_setup(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, stop_at: str
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import signal
import sys

from fastapi.testclient import TestClient
from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store import migration

def stop(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

backend = BackendService(sys.argv[1])
if sys.argv[2] == "schema":
    migration.upgrade_schema = stop
else:
    ensure = backend.store.ensure_project

    def ensure_then_stop():
        ensure()
        stop()

    backend.store.ensure_project = ensure_then_stop

TestClient(create_app(service=backend)).post(
    "/project/initialize", json={"provider": "claude_code", "assistant_orchestrator": "split"}
)
""",
            str(project_root),
            stop_at,
        ],
        capture_output=True,
        timeout=30,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()

    backend, http = _client(project_root)
    assert backend.initialized()
    assert not (project_root / ".mcp.json").exists()
    screened = []
    monkeypatch.setattr(backend, "_disable_absent_capabilities", lambda: screened.append(True))

    # The killed schema case must boot through the production startup audit
    # before a second HTTP request can reach the initializer.
    with http if stop_at == "schema" else nullcontext():
        _submit(http, "split")

    assert (project_root / ".mcp.json").is_file()
    assert screened == [True]
    assert backend.store.load_config()["staff_seeded_preset"] is not None
    assert (project_root / ".venv" / "bin" / "python").is_file()
    assert not backend.paths.initialization_pending_path.exists()


def test_a_compose_only_resubmit_keeps_user_staffing_and_capabilities(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    _set_roster(backend, [
        {**member, "uid": "my-main", "model": "opus", "effort": "high"}
        if member.get("slot") == "main" else member
        for member in _staff(backend)
    ])
    backend.patch_config_setting(path="capabilities.maple.enabled", value=True, actor="human")
    backend.paths.write_initialization_phase("compose")
    monkeypatch.setattr(backend, "_disable_absent_capabilities", lambda: backend.patch_config_setting(
        path="capabilities.maple.enabled", value=False, actor="system"
    ))

    _submit(http, "joint")

    assert _mains(backend)[0]["uid"] == "my-main"
    assert _mains(backend)[0]["model"] == "opus"
    assert _mains(backend)[0]["effort"] == "high"
    assert backend.store.load_config()["capabilities"]["maple"]["enabled"] is True
    assert not backend.paths.initialization_pending_path.exists()


@pytest.mark.parametrize("stop_before_stamp", [False, True], ids=["after-stamp-guard", "before-atomic-write"])
def test_a_stages_retry_respects_the_host_screen_stamp(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
    _isolate_initialization_from_host_capability_probes,
    stop_before_stamp: bool,
) -> None:
    backend, http = _client(project_root)
    real_screen = _isolate_initialization_from_host_capability_probes
    screens = []

    def screen():
        screens.append(True)
        with monkeypatch.context() as patch:
            patch.setattr(backend, "_capability_availability", lambda _: {"maple": {"available": False}})
            if stop_before_stamp and len(screens) == 1:
                replace = os.replace

                def stop_at_stamp(source, destination):
                    if Path(destination) == backend.paths.config_path and json.loads(
                        Path(source).read_text()
                    ).get("capability_host_screened"):
                        fail()
                    return replace(source, destination)

                patch.setattr(os, "replace", stop_at_stamp)
            return real_screen(backend)

    def fail(**_):
        raise RuntimeError("interrupted after screening")

    monkeypatch.setattr(backend, "_disable_absent_capabilities", screen)
    with monkeypatch.context() as patch:
        if not stop_before_stamp:
            patch.setattr(backend, "ensure_project_venv", fail)
        body = http.post("/project/initialize", json={
            "provider": "claude_code", "assistant_orchestrator": "joint",
        }).json()
        assert body["errors"][0]["message"] == "interrupted after screening"
    assert backend.first_initialization_phase() == "stages"
    assert backend.store.load_config()["capabilities"]["maple"]["enabled"] is stop_before_stamp
    backend.patch_config_setting(path="capabilities.maple.enabled", value=True, actor="human")

    _submit(http, "joint")

    assert backend.store.load_config()["capabilities"]["maple"]["enabled"] is not stop_before_stamp
    assert len(screens) == (2 if stop_before_stamp else 1)
    assert not backend.paths.initialization_pending_path.exists()


@pytest.mark.parametrize("forged_global", [False, True], ids=["probe-error", "global-stamp"])
def test_a_failed_screen_does_not_inherit_or_write_the_stamp(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
    _isolate_initialization_from_host_capability_probes,
    forged_global: bool,
) -> None:
    backend, http = _client(project_root)
    real_screen = _isolate_initialization_from_host_capability_probes
    monkeypatch.setattr(backend, "_disable_absent_capabilities", lambda: real_screen(backend))

    def fail_probe():
        raise RuntimeError("screen unavailable")

    def interrupt(**_):
        raise RuntimeError("setup interrupted")

    if forged_global:
        global_config.save_global_config({"capability_host_screened": True})

    with monkeypatch.context() as patch:
        patch.setattr(backend, "_capability_host_snapshot_for_ui", fail_probe)
        patch.setattr(backend, "ensure_project_venv", interrupt)
        reply = http.post("/project/initialize", json={
            "provider": "claude_code", "assistant_orchestrator": "joint",
        })
    assert reply.json()["errors"][0]["message"] == "setup interrupted"
    assert "capability_host_screened" not in backend.paths.settings_layers()["project"]

    with monkeypatch.context() as patch:
        def screen():
            with monkeypatch.context() as probe:
                probe.setattr(backend, "_capability_availability", lambda _: {"maple": {"available": False}})
                return real_screen(backend)

        patch.setattr(backend, "_disable_absent_capabilities", screen)
        _submit(http, "joint")

    assert backend.paths.settings_layers()["project"]["capability_host_screened"] is True
    assert backend.store.load_config()["capabilities"]["maple"]["enabled"] is False


def test_a_partial_host_snapshot_leaves_the_first_run_screen_pending(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
    _isolate_initialization_from_host_capability_probes,
) -> None:
    backend, http = _client(project_root)
    real_screen = _isolate_initialization_from_host_capability_probes
    snapshot = {
        "capabilities": {"latex": {"error": {"exception_type": "RuntimeError", "exception": "probe failed"}}},
        "availability": {"latex": {"available": True}, "maple": {"available": False}},
    }

    def interrupt(**_):
        raise RuntimeError("setup interrupted")

    monkeypatch.setattr(backend, "_disable_absent_capabilities", lambda: real_screen(backend))
    monkeypatch.setattr(backend, "_capability_host_snapshot_for_ui", lambda: snapshot)
    with monkeypatch.context() as patch:
        patch.setattr(backend, "ensure_project_venv", interrupt)
        reply = http.post("/project/initialize", json={
            "provider": "claude_code", "assistant_orchestrator": "joint",
        })
    assert reply.json()["errors"][0]["message"] == "setup interrupted"
    assert "capability_host_screened" not in backend.paths.settings_layers()["project"]
    assert backend.store.load_config()["capabilities"]["maple"]["enabled"]

    snapshot["capabilities"]["latex"]["error"] = None
    _submit(http, "joint")

    assert backend.paths.settings_layers()["project"]["capability_host_screened"] is True
    assert not backend.store.load_config()["capabilities"]["maple"]["enabled"]


@pytest.mark.parametrize("surface", ["initialize", "settings"])
def test_a_provider_switch_publishes_the_provider_and_roster_together(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, surface: str,
) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    backend.patch_staff_setting({"calculator": {"model": "sonnet", "effort": "low"}})
    writes = []
    replace = os.replace

    def observe(source, destination):
        replace(source, destination)
        if Path(destination) == backend.paths.config_path:
            config = backend.paths.load_config()
            calculator = next(member for member in config["staff"] if member["roles"] == ["calculator"])
            writes.append((config["provider"], calculator["model"], config["staff_memory"]))

    monkeypatch.setattr(os, "replace", observe)
    if surface == "initialize":
        _submit(http, "split", provider="codex")
    else:
        reply = http.post("/settings/provider", json={"provider": "codex"})
        assert reply.status_code == 200, reply.text

    assert writes == [("codex", "gpt-6.3-astra", {
        "claude_code": backend.store.load_config()["staff_memory"]["claude_code"],
    })]
    assert writes[0][2]["claude_code"]["calculator"] == {"model": "sonnet", "effort": "low"}


@pytest.mark.parametrize("phase", [None, "stages", "compose"])
def test_a_resubmit_switches_subagent_staffing_with_the_provider(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, phase: str | None,
) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    _with_main_models(backend)
    backend.patch_staff_setting({"calculator": {"model": "sonnet", "effort": "low"}})
    setups = []
    monkeypatch.setattr(backend, "run_initial_provider_setup", lambda: setups.append(
        backend.store.load_config()["provider"]
    ))
    if phase is not None:
        backend.paths.write_initialization_phase(phase)

    def calculator():
        return next(member for member in _staff(backend) if member["roles"] == ["calculator"])

    _submit(http, "joint", provider="codex")

    config = backend.store.load_config()
    assert config["provider"] == "codex"
    assert (calculator()["model"], calculator()["effort"]) == ("gpt-6.3-astra", "high")
    assert config["staff_memory"]["claude_code"]["calculator"] == {
        "model": "sonnet", "effort": "low",
    }
    assert _mains(backend)[0]["model"] == "opus"
    assert not backend.paths.initialization_pending_path.exists()

    _submit(http, "joint")

    assert (calculator()["model"], calculator()["effort"]) == ("sonnet", "low")
    assert backend.store.load_config()["staff_memory"]["codex"]["calculator"] == {
        "model": "gpt-6.3-astra", "effort": "high",
    }
    assert setups == ["codex", "claude_code"]


def test_an_empty_marker_requires_setup_even_after_seeding_and_composing(project_root: Path) -> None:
    backend, http = _client(project_root)
    backend.store.ensure_project()
    assert backend.seed_default_staffing(trigger="startup")["preset"] == "balanced"
    assert backend.compose_skills()["ok"]
    backend.paths.initialization_pending_path.touch()
    _set_roster(backend, [
        {**member, "uid": "my-main", "model": "opus"}
        if member.get("slot") == "main" else member
        for member in _staff(backend)
    ])
    assert not (project_root / ".mcp.json").exists()

    _submit(http, "joint")

    assert (project_root / ".mcp.json").is_file()
    assert _mains(backend)[0]["uid"] == "my-main"
    assert _mains(backend)[0]["model"] == "opus"
    assert not backend.paths.initialization_pending_path.exists()


def test_step2_finishes_pending_initialization_before_it_ends_the_wizard(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, http = _client(project_root)

    def fail():
        raise RuntimeError("provider setup interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(backend, "run_initial_provider_setup", fail)
        first = http.post("/project/initialize", json={
            "provider": "claude_code", "assistant_orchestrator": "joint",
        })
    assert first.json()["ok"] is False
    assert not (project_root / ".mcp.json").exists()

    assert http.post("/skills/compose", json={}).json()["ok"] is True
    assert backend.paths.initialization_pending_path.is_file()
    assert http.post("/project/wizard-step2/commit", json={}).json()["ok"] is True
    assert (project_root / ".mcp.json").exists()
    assert backend.store.load_config()["staff_seeded_preset"] == "balanced"
    assert backend.store.load_config()["wizard_active"] is False
    assert not backend.paths.initialization_pending_path.exists()


def test_guard_a_project_without_a_marker_skips_first_initialization_stages(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, http = _client(project_root)
    backend.store.ensure_project()

    def unexpected(*args, **kwargs):
        pytest.fail("a project from before first-initialization markers ran setup again")

    for stage in (
        "_disable_absent_capabilities",
        "ensure_project_venv",
        "run_initial_provider_setup",
        "seed_default_staffing",
    ):
        monkeypatch.setattr(backend, stage, unexpected)

    _submit(http, "joint")


def test_the_consent_a_resubmit_records_moves_settings_where_it_changed_the_layer(
    project_root: Path,
) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint", consent={"transcript_reading": True, "auto_whitelist_tools": True})

    before = _revisions(backend)
    _submit(http, "joint", consent={"transcript_reading": False, "auto_whitelist_tools": True})
    assert backend.store.load_config()["integration"]["transcript_reading"] is False
    assert _moved(before, backend) == {"settings": 1, "staffing": 0}

    before = _revisions(backend)
    _submit(http, "joint", consent={"transcript_reading": False, "auto_whitelist_tools": True})
    assert _moved(before, backend) == _NOTHING


def test_a_resubmit_with_invalid_incoming_staffing_leaves_consent_unchanged(project_root: Path) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    backend.store.update_staff_memory("codex", {"calculator": {"model": "gpt-6-astra", "effort": 5}})
    global_config.save_global_config({"integration": {"transcript_reading": True}})
    consent_path = global_config.global_config_path()
    before_consent = consent_path.read_bytes()
    before_project = backend.paths.config_path.read_bytes()
    before_phase = backend.first_initialization_phase()
    before_revisions = _revisions(backend)

    response = http.post("/project/initialize", json={
        "provider": "codex",
        "assistant_orchestrator": "joint",
        "consent": {"transcript_reading": False, "auto_whitelist_tools": False, "dont_ask_again": True},
    })

    assert response.status_code == 200 and not response.json()["ok"]
    assert response.json()["errors"][0]["field"] == "provider"
    assert backend.paths.config_path.read_bytes() == before_project
    assert backend.first_initialization_phase() == before_phase
    assert consent_path.read_bytes() == before_consent
    assert _moved(before_revisions, backend) == _NOTHING


def test_a_resubmit_while_a_sharing_install_holds_the_marker_answers_the_installs_refusal(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openphysics.store._internal as internal

    monkeypatch.setattr(internal, "_INSTALL_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(internal, "_INSTALL_POLL_SECONDS", 0.1)
    backend, http = _client(project_root)
    _submit(http, "joint")
    with sqlite3.connect(backend.paths.db_path) as conn:
        conn.execute(
            "INSERT INTO sharing_install_state (marker_id, operation, origin_id, checkpoint_id,"
            " phase, holder_token, staging_dir, journal_path, started_at, updated_at)"
            " VALUES ('default', 'pull', 'o', 'c', 'committing', 'another', '/s', '/j',"
            " '2026-01-01', '2026-01-01')"
        )
    file_before = backend.paths.config_path.read_bytes()

    response = http.post(
        "/project/initialize",
        json={"provider": "claude_code", "assistant_orchestrator": "split", "research_question": _QUESTION},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"].startswith("A sharing pull of c is in its committing phase")
    assert backend.paths.config_path.read_bytes() == file_before


# --- a choice the roster already has leaves the roster ----------------------


@pytest.mark.parametrize("choice", ["joint", "split"])
def test_a_resubmit_of_the_rosters_own_shape_leaves_it_byte_for_byte(
    project_root: Path, choice: str
) -> None:
    backend, http = _client(project_root)
    _submit(http, choice)
    _with_main_models(backend)
    staff = _staff(backend)
    file_before = backend.paths.config_path.read_bytes()
    before = _revisions(backend)

    _submit(http, choice)

    assert _staff(backend) == staff
    assert backend.paths.config_path.read_bytes() == file_before
    assert _moved(before, backend) == _NOTHING


def test_a_resubmit_keeps_the_seeded_main_uid(project_root: Path) -> None:
    backend, http = _client(project_root)
    backend.initialize_project()
    assert [m["uid"] for m in _mains(backend)] == [_SEEDED_MAIN]

    _submit(http, "joint")

    assert [m["uid"] for m in _mains(backend)] == [_SEEDED_MAIN]


def test_a_resubmit_of_the_other_shape_rewrites_the_mains_and_moves_staffing_once(
    project_root: Path,
) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    _with_main_models(backend)
    before = _revisions(backend)

    _submit(http, "split")

    assert [(m["roles"], m["model"]) for m in _mains(backend)] == [
        (["orchestrator"], None),
        (["assistant"], None),
    ]
    assert _moved(before, backend) == {"settings": 1, "staffing": 1}


def test_a_resubmit_over_a_custom_roster_rewrites_it(project_root: Path) -> None:
    backend, http = _client(project_root)
    _submit(http, "joint")
    staff = _staff(backend)
    custom = {**staff[0], "roles": ["orchestrator", "assistant", "writer"], "model": "opus"}
    _set_roster(backend, [custom, *[m for m in staff[1:] if m.get("roles") != ["writer"]]])

    _submit(http, "joint")

    assert [(m["uid"], m["roles"], m["model"]) for m in _mains(backend)] == [
        ("main", ["orchestrator", "assistant"], None)
    ]
    assert any(m.get("roles") == ["writer"] and m.get("slot") == "subagent" for m in _staff(backend))


@pytest.mark.parametrize("choice", ["joint", "split"])
def test_the_switch_to_the_rosters_own_shape_leaves_the_model_and_moves_nothing(
    project_root: Path, choice: str
) -> None:
    backend, http = _client(project_root)
    _submit(http, choice)
    _with_main_models(backend)
    staff = _staff(backend)
    before = _revisions(backend)

    response = http.post("/settings/assistant-orchestrator", json={"value": choice})

    assert response.status_code == 200, response.text
    assert _staff(backend) == staff
    assert _moved(before, backend) == _NOTHING


def _joint_main(**fields: Any) -> dict[str, Any]:
    return {"uid": "main", "slot": "main", "enabled": True,
            "roles": ["orchestrator", "assistant"], "model": "opus", "effort": None, **fields}


def _split_mains(orchestrator_uid: str, assistant_uid: str) -> list[dict[str, Any]]:
    return [
        {"uid": orchestrator_uid, "slot": "main", "enabled": True, "roles": ["orchestrator"],
         "model": "opus", "effort": None},
        {"uid": assistant_uid, "slot": "main", "enabled": True, "roles": ["assistant"],
         "model": "opus", "effort": None},
    ]


def _without_uid(member: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in member.items() if key != "uid"}


# Rosters of the chosen shape that no compose takes as they stand.
_BROKEN: dict[str, tuple[str, Any]] = {
    "a disabled main": ("joint", lambda subs: [_joint_main(enabled=False), *subs]),
    "a main with no uid": ("joint", lambda subs: [_without_uid(_joint_main()), *subs]),
    "a main with a blank uid": ("joint", lambda subs: [_joint_main(uid="  "), *subs]),
    "two mains whose uids are one once stripped": (
        "split", lambda subs: [*_split_mains("main-x", " main-x"), *subs]
    ),
    "a main whose uid a subagent carries": (
        "joint", lambda subs: [_joint_main(uid="shared"), {**subs[0], "uid": "shared"}, *subs[1:]]
    ),
    "an entry that is no member": ("joint", lambda subs: [_joint_main(), "a stray line", *subs]),
}


@pytest.mark.parametrize("name", list(_BROKEN))
@pytest.mark.parametrize("surface", ["resubmit", "switch"])
def test_a_roster_of_the_chosen_shape_no_compose_takes_is_rebuilt(
    project_root: Path, name: str, surface: str
) -> None:
    """A guard: the rebuild repairs each of these before the change too."""
    backend, http = _client(project_root)
    _submit(http, "joint")
    subagents = [m for m in _staff(backend) if m.get("slot") == "subagent"]
    choice, build = _BROKEN[name]
    _set_roster(backend, build(subagents))

    if surface == "resubmit":
        _submit(http, choice)
    else:
        response = http.post("/settings/assistant-orchestrator", json={"value": choice})
        assert response.status_code == 200, response.text

    expected = (
        [("main", ["orchestrator", "assistant"])]
        if choice == "joint"
        else [("main-orchestrator", ["orchestrator"]), ("main-assistant", ["assistant"])]
    )
    assert [(m["uid"], m["roles"]) for m in _mains(backend)] == expected
    assert all(m["enabled"] and m["model"] is None for m in _mains(backend))
    assert all(isinstance(m, dict) for m in _staff(backend))
    assert http.post("/skills/compose", json={}).json()["ok"] is True
