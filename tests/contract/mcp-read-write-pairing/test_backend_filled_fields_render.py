"""Every backend-filled instruction must reach the agent that reads the brief.

A field the backend computes but the formatter never emits is inert: the agent
reads the *rendered* brief, not `payload_json`. `write_up_directory` shipped in
exactly that state — stored, mkdir'd, contract-documented, and invisible — while
its unit tests passed, because they asserted the payload row rather than the
rendered string.

The field roster is derived from `WRITE_BRIEF_CONTRACT` itself, so a newly
backend-filled field joins this check automatically instead of needing someone to
remember it. Lifecycle fields are records for the engine. A retired dispatch
cannot fetch its brief, and the engine applies a blessing when the brief is read.
"""

from __future__ import annotations

import inspect

import pytest

from openphysics.formatting import comm as comm_formatting
from openphysics.mcp.comm_tools import BRIEF_LIFECYCLE_FIELDS, WRITE_BRIEF_CONTRACT


def _backend_filled_fields() -> list[str]:
    names = [
        rule.backend_filled_field
        for rule in WRITE_BRIEF_CONTRACT
        if rule.backend_filled_field and rule.backend_filled_field not in BRIEF_LIFECYCLE_FIELDS
    ]
    assert names, "WRITE_BRIEF_CONTRACT declares no backend-filled fields"
    return names


@pytest.mark.parametrize("field", _backend_filled_fields())
def test_backend_filled_field_is_referenced_by_the_brief_formatter(field: str) -> None:
    """The formatter must name the field, or the agent never sees its value."""
    source = inspect.getsource(comm_formatting)
    assert field in source, (
        f"`{field}` is backend-filled but never referenced in "
        "openphysics.formatting.comm — the agent reads the rendered brief, so a "
        "field the formatter ignores is written for nobody."
    )
