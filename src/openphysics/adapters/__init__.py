"""Harness adapter generator.

Thin orchestration over the per-harness provider adapters under
:mod:`openphysics.providers`. The provider modules own the actual
render contract (paths, frontmatter, color assignment, stale cleanup);
this package owns:

- a single :func:`regenerate` entry point that calls each harness
  adapter and aggregates :class:`RenderTarget` results;
- a per-harness adapter directory mapping (used by readiness tests);
- a :func:`check_idempotent` helper that runs :func:`regenerate` twice
  back-to-back and asserts the on-disk content does not drift;
- the substitution-aware drift comparison ``openphysics upgrade`` blocks on
  (:func:`compose_with_substitution_sentinels` plus :mod:`.drift`).
"""

from .drift import (
    build_substitution_template,
    differs_only_in_substitutions,
    sentinel_for_token,
)
from .generate import (
    HARNESS_DIR_NAMES,
    AdapterDriftError,
    HarnessAdapterResult,
    RegenerationResult,
    check_idempotent,
    compose_with_substitution_sentinels,
    declared_substitution_sentinels,
    harness_agents_dir,
    regenerate,
    regenerate_for_harness,
)

__all__ = [
    "AdapterDriftError",
    "HARNESS_DIR_NAMES",
    "HarnessAdapterResult",
    "RegenerationResult",
    "build_substitution_template",
    "check_idempotent",
    "compose_with_substitution_sentinels",
    "declared_substitution_sentinels",
    "differs_only_in_substitutions",
    "harness_agents_dir",
    "regenerate",
    "regenerate_for_harness",
    "sentinel_for_token",
]
