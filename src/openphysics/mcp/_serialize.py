"""JSON serialization helper for MCP tool results without dedicated formatters."""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any


def _safe(item: Any) -> Any:
    if is_dataclass(item):
        return _safe(asdict(item))
    if isinstance(item, Path):
        return str(item)
    if isinstance(item, dict):
        return {str(key): _safe(value) for key, value in item.items()}
    if isinstance(item, (list, tuple, set)):
        return [_safe(value) for value in item]
    return item


def json_text(value: Any) -> str:
    """Serialize ``value`` to indented sorted JSON, unwrapping dataclasses/paths."""

    return json.dumps(_safe(value), indent=2, sort_keys=True, default=str)
