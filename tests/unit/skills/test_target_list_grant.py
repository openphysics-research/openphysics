"""Who holds ``target.list_targets``.

The Assistant alone, and only where the Assistant and the Orchestrator are two
threads: the Orchestrator is shown the active targets alone, and neither the
joint main nor any subagent holds a list of the targets. Read from the composed
grants of a real composition.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService

TOOL = "target.list_targets"


def _holders(project_root: Path, *, split: bool) -> dict[str, bool]:
    """Whether each composed staff member's grant holds the tool."""
    service = BackendService(project_root)
    service.initialize_project()
    if split:
        service.set_assistant_orchestrator("split")
    service.compose_skills()
    return {
        key: TOOL in (service.role_set_tool_grant(key) or frozenset())
        for key in service.composed_role_set_keys()
    }


@pytest.mark.parametrize("split", [True, False])
def test_the_split_assistant_alone_holds_it(project_root: Path, split: bool) -> None:
    holders = _holders(project_root, split=split)
    assert len(holders) > 2, holders
    if split:
        assert holders.pop("assistant") is True
        assert "orchestrator" in holders
    else:
        assert "orchestrator--assistant" in holders
    assert not any(holders.values()), [key for key, held in holders.items() if held]
