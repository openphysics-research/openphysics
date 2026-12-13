"""Shared ``inspect.Signature`` helpers for MCP tool registration.

Returns kw-only ``Parameter``
objects so FastMCP can pull a clean parameter list off
``handler.__signature__``.
"""

from __future__ import annotations

import inspect
from typing import Any


def tool_signature(*parameters: inspect.Parameter) -> inspect.Signature:
    return inspect.Signature(parameters, return_annotation=str)


def required_param(name: str, annotation: Any) -> inspect.Parameter:
    return inspect.Parameter(
        name,
        inspect.Parameter.KEYWORD_ONLY,
        annotation=annotation,
    )


def optional_param(name: str, annotation: Any, default: Any = None) -> inspect.Parameter:
    return inspect.Parameter(
        name,
        inspect.Parameter.KEYWORD_ONLY,
        annotation=annotation,
        default=default,
    )
