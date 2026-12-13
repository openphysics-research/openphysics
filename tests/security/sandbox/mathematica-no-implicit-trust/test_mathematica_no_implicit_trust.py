"""Trusted library roots come from project config only.

The Mathematica capability's ``effective_library_dirs`` MUST NOT include
any path that the project config did not explicitly list. There are no
auto-detected, OS-detected, or home-directory implicit roots. Every
trusted root is named in
``capabilities.mathematica.trusted_library_dirs``.

This pins the contract by exercising ``MathematicaConfig`` with an empty
config and asserting:

1. With no explicit roots, ``effective_library_dirs()`` returns an
   empty list — no implicit path of any kind.
2. Adding a ``trusted_library_dirs`` entry actually surfaces it
   (positive control — the config-only path works).
3. Non-existent paths in config are silently dropped (we never
   advertise unreal paths).
"""

from __future__ import annotations

from pathlib import Path

from openphysics.capabilities.mathematica import MathematicaConfig


def test_default_config_yields_no_implicit_roots() -> None:
    config = MathematicaConfig()
    config.trusted_library_dirs = []
    assert config.effective_library_dirs() == [], (
        "T-DNT-2 forbids implicit trusted roots; "
        "an empty config must yield an empty root list."
    )


def test_config_supplied_dirs_are_honored(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit-lib"
    explicit.mkdir()
    config = MathematicaConfig()
    config.trusted_library_dirs = [str(explicit)]
    roots = config.effective_library_dirs()
    assert roots == [explicit.resolve()], (
        "Config-listed roots must be returned exactly; "
        "no implicit roots may be added alongside them."
    )


def test_nonexistent_config_path_silently_dropped() -> None:
    """Missing roots are filtered out so we never advertise unreal paths."""
    config = MathematicaConfig()
    config.trusted_library_dirs = ["/this/path/does/not/exist/anywhere"]
    assert config.effective_library_dirs() == []
