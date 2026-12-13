"""Composer-time predicate evaluator and state namespaces.

The pieces here are consumed by :mod:`openphysics.skills.compositor` to
evaluate fragment ``applies_when`` predicates and gate fragment inclusion.
"""

from .compose_state_builder import build_compose_state
from .predicate_evaluator import (
    ComposeState,
    evaluate,
    evaluate_with_diagnostics,
)
from .state_namespaces import (
    COMPOSE_STATE_KEYS,
    KNOWN_BRIEF_KEYS,
    KNOWN_STAFFING_ATTRS,
    KNOWN_STATE_KEYS,
    NAMESPACES,
    SERVE_STATE_KEYS,
    delivery_time_error,
    namespace_of,
    validate_predicate_key,
)
from .tool_registry import (
    ToolClassification,
    known_tool_ids,
    load_mcp_tool_classifications,
    prenode_specific_tool_ids,
)

__all__ = [
    "COMPOSE_STATE_KEYS",
    "ComposeState",
    "KNOWN_BRIEF_KEYS",
    "KNOWN_STAFFING_ATTRS",
    "KNOWN_STATE_KEYS",
    "NAMESPACES",
    "SERVE_STATE_KEYS",
    "ToolClassification",
    "build_compose_state",
    "delivery_time_error",
    "evaluate",
    "evaluate_with_diagnostics",
    "known_tool_ids",
    "load_mcp_tool_classifications",
    "namespace_of",
    "prenode_specific_tool_ids",
    "validate_predicate_key",
]
