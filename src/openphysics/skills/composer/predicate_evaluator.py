"""AND-of-key-membership predicate evaluator for fragment inclusion.

Predicate language v1:

- ``applies_when`` is an optional mapping on every fragment kind.
- An empty or absent mapping evaluates true (fragment is always included).
- A non-empty mapping evaluates true iff *every* key matches the corresponding
  state-namespace value. A scalar expected value matches by equality; a
  list/tuple expected value matches by set membership (the fragment is
  included if the runtime value is one of the listed allowed values). The
  compositor silently omits fragments whose predicate evaluates false.
- Unknown predicate keys default to a false match and surface as an
  ``applies_when_unknown_key`` diagnostic (warning).

State namespaces are defined in :mod:`.state_namespaces`. The runtime view
of those namespaces is supplied via :class:`ComposeState`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from openphysics.skills.library import SkillDiagnostic

from .state_namespaces import namespace_of, validate_predicate_key


_UNSET = object()

# Predicate values are a scalar or a flat list/tuple of scalars. Anything else
# (a mapping, a set, a nested list) is structurally invalid and surfaces as an
# ``applies_when_invalid_value`` diagnostic rather than a compose-time exception.
_SCALAR_TYPES = (str, int, float, bool, type(None))


def _is_valid_predicate_value(expected: Any) -> bool:
    if isinstance(expected, _SCALAR_TYPES):
        return True
    if isinstance(expected, (list, tuple)):
        return all(isinstance(item, _SCALAR_TYPES) for item in expected)
    return False


@dataclass(frozen=True, slots=True)
class ComposeState:
    """Runtime values backing :func:`evaluate`.

    The four fields are the namespaces registered in
    :mod:`.state_namespaces`. The ``startup_brief_has`` namespace is a
    single-key check: the predicate
    value is a fragment id, and the match is set-membership in
    :attr:`startup_brief_has`.
    """

    state: Mapping[str, Any] = field(default_factory=dict)
    staffing: Mapping[str, Any] = field(default_factory=dict)
    brief: Mapping[str, Any] = field(default_factory=dict)
    startup_brief_has: frozenset[str] = field(default_factory=frozenset)


def evaluate(
    predicate: Mapping[str, Any] | None,
    state: ComposeState,
) -> bool:
    """Return ``True`` iff every key in ``predicate`` matches ``state``.

    A scalar ``expected`` matches by equality; a list/tuple ``expected``
    matches by set membership (any listed value is acceptable). Empty or
    absent predicate → ``True``. Unknown predicate keys → ``False``
    (warning surfaced via :func:`evaluate_with_diagnostics`).
    """
    if not predicate:
        return True
    if not isinstance(predicate, Mapping):
        return False
    for key, expected in predicate.items():
        try:
            actual = _lookup(key, expected, state)
            if actual is _UNSET:
                return False
            if isinstance(expected, (list, tuple)):
                if actual not in expected:
                    return False
            elif actual != expected:
                return False
        except TypeError:
            # An unhashable or otherwise uncomparable authored value cannot
            # match a runtime value; exclude the fragment rather than letting
            # the exception escape and take down the whole compose.
            return False
    return True


def evaluate_with_diagnostics(
    predicate: Mapping[str, Any] | None,
    state: ComposeState,
    *,
    source_path: str | None = None,
    fragment_id: str | None = None,
) -> tuple[bool, list[SkillDiagnostic]]:
    """Evaluate ``predicate`` and emit warnings for unknown predicate keys.

    The boolean return follows the same rules as :func:`evaluate`. The
    diagnostic list carries one ``applies_when_unknown_key`` warning per
    unrecognized key and one ``applies_when_not_mapping`` error if
    ``predicate`` is provided but not a mapping.
    """
    diagnostics: list[SkillDiagnostic] = []
    if predicate is None:
        return True, diagnostics
    if not isinstance(predicate, Mapping):
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="applies_when_not_mapping",
                message=(
                    f"Fragment '{fragment_id}' applies_when must be a mapping; "
                    f"got {type(predicate).__name__}."
                ),
                path=source_path,
                block_id=fragment_id,
            )
        )
        return False, diagnostics
    if not predicate:
        return True, diagnostics
    for key, expected in predicate.items():
        if not validate_predicate_key(str(key)):
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="applies_when_unknown_key",
                    message=(
                        f"Fragment '{fragment_id}' applies_when references "
                        f"unknown state-namespace key '{key}'. The predicate "
                        "evaluates false for unknown keys."
                    ),
                    path=source_path,
                    block_id=fragment_id,
                )
            )
        if not _is_valid_predicate_value(expected):
            if isinstance(expected, (list, tuple)) and any(
                isinstance(item, _SCALAR_TYPES) for item in expected
            ):
                # Partially valid list: matching proceeds on the valid
                # members, so the diagnostic must not claim exclusion.
                message = (
                    f"Fragment '{fragment_id}' applies_when key '{key}' has "
                    "non-scalar members in its list value; they are ignored "
                    "and matching proceeds on the valid members."
                )
            else:
                message = (
                    f"Fragment '{fragment_id}' applies_when key '{key}' has "
                    f"an invalid value of type {type(expected).__name__}; "
                    "predicate values must be a scalar or a list of scalars. "
                    "The predicate evaluates false."
                )
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="applies_when_invalid_value",
                    message=message,
                    path=source_path,
                    block_id=fragment_id,
                )
            )
    return evaluate(predicate, state), diagnostics


def _lookup(key: str, expected: Any, state: ComposeState) -> Any:
    """Resolve ``key`` against the appropriate namespace in ``state``.

    Returns the actual value to compare against ``expected``, or the
    sentinel ``_UNSET`` if the key is unrecognized or absent from the
    namespace at compose time. The ``startup_brief_has`` namespace is
    special-cased: the predicate evaluates true iff ``expected`` is a
    member of the runtime set, so we surface ``expected`` itself as the
    "actual" value when the membership check succeeds.
    """
    if key == "startup_brief_has":
        # Scalar expected → single-membership; list/tuple expected → any-member
        # (the fragment applies if the runtime set holds any listed id). An
        # unhashable candidate cannot be a set member, so it is skipped rather
        # than raising.
        candidates = expected if isinstance(expected, (list, tuple)) else (expected,)
        for candidate in candidates:
            try:
                present = candidate in state.startup_brief_has
            except TypeError:
                present = False
            if present:
                return candidate
        return _UNSET
    namespace = namespace_of(key)
    if namespace is None:
        return _UNSET
    if namespace == "state":
        return state.state.get(key, _UNSET)
    if namespace == "brief":
        return state.brief.get(key, _UNSET)
    if namespace == "staffing":
        return state.staffing.get(key, _UNSET)
    return _UNSET
