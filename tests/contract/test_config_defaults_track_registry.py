"""``DEFAULT_CONFIG``'s vocab-backed defaults derive from the registry (DF1-7).

One default, one place: the config defaults for the controlled-vocabulary fields
are the registry vocabularies' defaults, not independently-maintained literals.
A literal here would be a second definition that could drift from the generated
client constants (``VERDICT_DEFAULT`` etc.) — the divergence DF1-7 flagged.
"""

from __future__ import annotations

from openphysics.project import DEFAULT_CONFIG
from openphysics.vocab import (
    KNOWLEDGE_SOURCE_STRICTNESS,
    PROVIDER,
    VERDICT,
)


def test_config_defaults_track_the_registry() -> None:
    assert DEFAULT_CONFIG["provider"] == PROVIDER.default
    assert (
        DEFAULT_CONFIG["workflow"]["knowledge_source_strictness"]
        == KNOWLEDGE_SOURCE_STRICTNESS.default
    )
    assert DEFAULT_CONFIG["workflow"]["verdict_threshold"] == VERDICT.default
