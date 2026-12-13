"""Contract: the backend's generated vocabulary Literals stay fresh.

``openphysics/_vocab_literals.py`` is generated from ``openphysics/vocab.py`` and
re-exported by ``common.py`` / ``phases.py`` / ``launch.py``. If a ``Vocab``
changes without regenerating, or the file is hand-edited, this test fails —
vocabulary drift between the registry and the backend's ``Literal`` aliases
becomes a failing test rather than a silent divergence.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.vocab_codegen import render_vocab_literals

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GENERATED = _REPO_ROOT / "src" / "openphysics" / "_vocab_literals.py"


def test_generated_vocab_literals_matches_registry() -> None:
    assert _GENERATED.exists(), f"missing generated file: {_GENERATED}"
    committed = _GENERATED.read_text(encoding="utf-8")
    assert committed == render_vocab_literals(), (
        "src/openphysics/_vocab_literals.py is out of date.\n"
        "Run: python -P -m openphysics.vocab_codegen"
    )
