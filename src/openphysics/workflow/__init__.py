"""Workflow state machine.

Public surface:

  - Target-state vocabulary (:data:`TARGET_STATES`) and the frozen
    transition graph (:data:`TARGET_TRANSITIONS`).
  - Transition-graph validator (:func:`validate_target_transition`).
  - Startup audit (:func:`audit_startup`).
  - Per-target transition modules under :mod:`.transitions`.
"""

from __future__ import annotations

from .state_machine import (
    TARGET_STATES,
    TARGET_TRANSITIONS,
    InvalidTransition,
    TargetState,
    audit_startup,
    validate_target_transition,
)
from . import transitions


__all__ = [
    "TARGET_STATES",
    "TARGET_TRANSITIONS",
    "TargetState",
    "InvalidTransition",
    "audit_startup",
    "transitions",
    "validate_target_transition",
]
