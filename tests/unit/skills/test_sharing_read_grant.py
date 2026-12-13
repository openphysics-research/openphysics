"""Who holds the ``share.*`` tools.

The Assistant, through ``tool_group.sharing_read``: the Assistant where the
Assistant and the Orchestrator are two threads, the joint main where they are
one, and no other staff member. Read from the composed grants of a real
composition.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService

TOOLS = (
    "share.list_origins",
    "share.list_checkpoints",
    "share.get_checkpoint",
    "share.list_contents",
    "share.inspect",
    "share.diff",
)


def _holders(project_root: Path, *, split: bool) -> dict[str, dict[str, bool]]:
    """Whether each composed staff member's grant holds each tool."""
    service = BackendService(project_root)
    service.initialize_project()
    if split:
        service.set_assistant_orchestrator("split")
    service.compose_skills()
    grants = {
        key: service.role_set_tool_grant(key) or frozenset()
        for key in service.composed_role_set_keys()
    }
    return {tool: {key: tool in grant for key, grant in grants.items()} for tool in TOOLS}


@pytest.mark.parametrize("split", [True, False])
def test_the_assistant_alone_holds_each_sharing_tool(project_root: Path, split: bool) -> None:
    holders = _holders(project_root, split=split)
    main = "assistant" if split else "orchestrator--assistant"
    for tool, held in holders.items():
        assert len(held) > 2, held
        assert held.pop(main) is True, tool
        if split:
            assert "orchestrator" in held
        assert not any(held.values()), (tool, [key for key, holds in held.items() if holds])
