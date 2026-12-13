"""A provider switch answers what its setup did beside the config.

``update_provider_setting`` runs the incoming provider's initial setup actions
and answers the config with one key beside it, ``provider_setup``:
``{results, error}`` — the result of each action that completed, as
``POST /provider/setup-action`` answers one, and the failure's message where an
action raised. A call that did not switch answers the config alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.providers.base import SetupAction, SetupActionResult
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.service import BackendService


def _initialized(project_root: Path, provider: str) -> TestClient:
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize", json={"provider": provider, "assistant_orchestrator": "split"}
    )
    assert response.status_code == 200, response.text
    assert response.json().get("initialized") is True
    return client


@pytest.fixture()
def answered(monkeypatch) -> list[Any]:
    """What ``run_provider_setup_action`` answered, call by call."""
    original = BackendService.run_provider_setup_action
    calls: list[Any] = []

    def recording(self, *, action_id: str, **kwargs: Any) -> Any:
        result = original(self, action_id=action_id, **kwargs)
        calls.append(result)
        return result

    monkeypatch.setattr(BackendService, "run_provider_setup_action", recording)
    return calls


@pytest.fixture()
def composes(monkeypatch) -> list[str]:
    """The triggers of the composes the service was asked for."""
    original = BackendService.request_compose
    triggers: list[str] = []

    def recording(self, *args: Any, **kwargs: Any) -> Any:
        triggers.append(str(kwargs.get("trigger")))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BackendService, "request_compose", recording)
    return triggers


def _second_action(monkeypatch, behaviour) -> None:
    """Give Claude Code a second initial action, run after its configure step."""
    configure = ClaudeCodeAdapter.run_setup_action
    offered = ClaudeCodeAdapter.setup_actions

    def setup_actions(self) -> list[SetupAction]:
        return [
            *offered(self),
            SetupAction(id="claude_code.second", label="Second", provider="claude_code"),
        ]

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        if action_id == "second":
            return behaviour()
        return configure(self, action_id, project_root)

    monkeypatch.setattr(ClaudeCodeAdapter, "setup_actions", setup_actions)
    monkeypatch.setattr(
        ClaudeCodeAdapter,
        "initial_setup_action_ids",
        lambda self: ("claude_code.create_mcp_config", "claude_code.second"),
    )
    monkeypatch.setattr(ClaudeCodeAdapter, "run_setup_action", run_setup_action)


def test_a_switch_answers_the_configure_action_s_result(project_root, answered, composes) -> None:
    client = _initialized(project_root, "codex")
    answered.clear()
    composes.clear()

    response = client.post("/settings/provider", json={"provider": "claude_code"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "claude_code"
    setup = body["provider_setup"]
    assert setup["error"] is None
    assert len(answered) == 1
    assert setup["results"] == answered
    [result] = setup["results"]
    assert result["action_id"] == "create_mcp_config"
    assert isinstance(result["message"], str) and result["message"].strip()
    assert isinstance(result["metadata"], dict)
    assert str(project_root / ".mcp.json") in result["changed_files"]
    assert composes == ["provider_switch:claude_code"]


def test_the_service_answers_the_same_key(project_root, answered) -> None:
    service = BackendService(project_root)
    service.paths.update_config(lambda config: {**config, "provider": "codex"})
    service.invalidate_runtime_state("provider", "transcripts")
    service.initialize_project()
    answered.clear()

    answer = service.update_provider_setting("claude_code")

    assert answer["provider_setup"] == {"results": answered, "error": None}
    assert [result["action_id"] for result in answered] == ["create_mcp_config"]


def test_a_switch_whose_action_refuses_answers_the_refusal(project_root, composes) -> None:
    client = _initialized(project_root, "codex")
    (project_root / ".mcp.json").write_text("{ not json", encoding="utf-8")
    composes.clear()

    response = client.post("/settings/provider", json={"provider": "claude_code"})

    assert response.status_code == 200, response.text
    body = response.json()
    setup = body["provider_setup"]
    assert setup["results"] == []
    assert isinstance(setup["error"], str) and ".mcp.json" in setup["error"]
    assert body["provider"] == "claude_code"
    assert client.get("/settings").json()["provider"] == "claude_code", "the provider changed"
    assert composes == ["provider_switch:claude_code"], "and the compose was requested"


def test_a_switch_whose_setup_failed_says_so_in_the_engine_log(project_root) -> None:
    from openphysics.logging import read_log_records
    from openphysics.project import ProjectPaths

    client = _initialized(project_root, "codex")
    (project_root / ".mcp.json").write_text("{ not json", encoding="utf-8")

    body = client.post("/settings/provider", json={"provider": "claude_code"}).json()

    failures = [
        record
        for record in read_log_records(ProjectPaths(project_root))
        if record.get("event") == "provider_switch_setup_failed"
    ]
    assert len(failures) == 1
    context = failures[0].get("context") or {}
    assert context.get("provider") == "claude_code"
    assert context.get("exception") == body["provider_setup"]["error"]


def test_a_second_action_that_raises_keeps_the_first_s_result(
    project_root, monkeypatch, answered
) -> None:
    client = _initialized(project_root, "codex")
    answered.clear()

    def refuse() -> SetupActionResult:
        raise ValueError("the second action refused")

    _second_action(monkeypatch, refuse)
    body = client.post("/settings/provider", json={"provider": "claude_code"}).json()

    setup = body["provider_setup"]
    assert [result["action_id"] for result in setup["results"]] == ["create_mcp_config"]
    assert setup["results"] == answered
    assert setup["error"] == "the second action refused"


def test_two_actions_that_complete_answer_both_results_in_the_order_they_ran(
    project_root, monkeypatch
) -> None:
    client = _initialized(project_root, "codex")
    _second_action(
        monkeypatch,
        lambda: SetupActionResult(action_id="second", message="The second action ran."),
    )

    body = client.post("/settings/provider", json={"provider": "claude_code"}).json()

    setup = body["provider_setup"]
    assert setup["error"] is None
    assert [result["action_id"] for result in setup["results"]] == ["create_mcp_config", "second"]
    assert setup["results"][1] == {
        "action_id": "second",
        "message": "The second action ran.",
        "changed_files": [],
        "metadata": {},
    }


@pytest.mark.parametrize("message", ["", "   \n"])
def test_an_action_raising_with_no_message_is_named_by_its_type(
    project_root, monkeypatch, message
) -> None:
    client = _initialized(project_root, "codex")

    def refuse() -> SetupActionResult:
        raise RuntimeError(message)

    _second_action(monkeypatch, refuse)
    body = client.post("/settings/provider", json={"provider": "claude_code"}).json()

    assert body["provider_setup"]["error"] == "RuntimeError"
    assert len(body["provider_setup"]["results"]) == 1


def test_a_call_naming_the_provider_in_force_answers_the_config_alone(project_root) -> None:
    client = _initialized(project_root, "claude_code")

    response = client.post("/settings/provider", json={"provider": "claude_code"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert "provider_setup" not in body
    assert body == client.get("/settings").json()


def test_an_unknown_provider_is_refused_and_changes_nothing(project_root) -> None:
    client = _initialized(project_root, "claude_code")

    response = client.post("/settings/provider", json={"provider": "no_such_harness"})

    assert response.status_code == 400, response.text
    assert client.get("/settings").json()["provider"] == "claude_code"


def test_a_switch_in_an_authoring_checkout_answers_no_key(project_root) -> None:
    from openphysics.authoring_mode import MARKER_KIND, MARKER_VERSION, marker_path

    _initialized(project_root, "claude_code")
    marker = marker_path(project_root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps({"kind": MARKER_KIND, "version": MARKER_VERSION}), encoding="utf-8"
    )
    client = TestClient(create_app(project_root=project_root))

    response = client.post("/settings/provider", json={"provider": "codex"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "codex"
    assert "provider_setup" not in body


def test_the_answer_s_config_is_the_one_get_settings_answers_after_the_call(project_root) -> None:
    client = _initialized(project_root, "claude_code")
    # Leave Claude Code with a roster of its own, so coming back restores it.
    patched = client.post(
        "/settings/patch",
        json={"path": "staff", "value": {"scout": {"model": "haiku", "effort": "low"}}, "scope": "project"},
    )
    assert patched.status_code == 200, patched.text
    assert client.post("/settings/provider", json={"provider": "codex"}).status_code == 200

    response = client.post("/settings/provider", json={"provider": "claude_code"})

    assert response.status_code == 200, response.text
    body = response.json()
    config = {key: value for key, value in body.items() if key != "provider_setup"}
    after = client.get("/settings").json()
    assert config == after
    scout = [member for member in after["staff"] if member.get("roles") == ["scout"]]
    assert [(member["model"], member["effort"]) for member in scout] == [("haiku", "low")]


def test_a_reinitialization_under_another_provider_whose_setup_refuses_answers_the_envelope(
    project_root,
) -> None:
    client = _initialized(project_root, "codex")
    (project_root / ".mcp.json").write_text("{ not json", encoding="utf-8")

    response = client.post(
        "/project/initialize", json={"provider": "claude_code", "assistant_orchestrator": "split"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("ok") is False
    [error] = body["errors"]
    assert error["field"] == "_provider_setup"
    assert ".mcp.json" in error["message"]
    assert (project_root / ".openphysics").exists()
