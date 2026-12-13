"""Audience projection for node Notes in live and checkpoint change records."""

from collections.abc import Mapping
from typing import Any


def without_node_note_values(change: Mapping[str, Any]) -> Mapping[str, Any]:
    """Keep the audit event and withhold the private text it recorded."""
    if change.get("target_kind") == "node" and change.get("field") == "notes":
        return {key: value for key, value in change.items() if key not in ("old_value", "new_value")}
    return change
