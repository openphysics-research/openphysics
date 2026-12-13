"""A write of ``-1``, no limit, to ``capabilities.literature.citation_result_limit``.

A person's write applies at either scope; an agent's write is applied or
staged as its write of any other value is, and the accept of a staged ``-1``
applies it. The user-global layer is isolated by the autouse fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService

_PATH = "capabilities.literature.citation_result_limit"


def _service(root: Path) -> BackendService:
    service = BackendService(root)
    service.initialize_project()
    return service


def _limit(service: BackendService) -> object:
    return service.get_settings()["capabilities"]["literature"]["citation_result_limit"]


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_persons_write_of_minus_one_applies(project_root, scope) -> None:
    service = _service(project_root)
    service.patch_config_setting(path=_PATH, value=-1, scope=scope, actor="human")
    assert _limit(service) == -1


def test_an_agents_write_of_minus_one_applies_on_a_fresh_project(project_root) -> None:
    service = _service(project_root)
    [row] = service.set_config(values={_PATH: -1}, actor="agent")["outcomes"]
    assert (row["path"], row["status"]) == (_PATH, "applied")
    assert _limit(service) == -1


def test_an_agents_write_of_minus_one_stages_once_the_user_decided_and_accepted_applies(
    project_root,
) -> None:
    service = _service(project_root)
    service.patch_config_setting(path=_PATH, value=50, actor="human")
    [row] = service.set_config(values={_PATH: -1}, actor="agent")["outcomes"]
    assert (row["path"], row["status"]) == (_PATH, "staged")
    assert _limit(service) == 50

    assert service.resolve_pending_config_edit(accept=True)["ok"] is True
    assert _limit(service) == -1


def test_an_agents_write_of_another_negative_is_rejected(project_root) -> None:
    service = _service(project_root)
    [row] = service.set_config(values={_PATH: -2}, actor="agent")["outcomes"]
    assert (row["status"], row["message"]) == (
        "rejected",
        f"{_PATH} must be >= 0, or -1 for no limit.",
    )
    assert _limit(service) == 100
