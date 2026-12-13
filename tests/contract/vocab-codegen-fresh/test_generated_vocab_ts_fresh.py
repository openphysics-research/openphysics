"""Contract: the extension's generated vocabulary TypeScript stays fresh.

``openphysics-extension/src/generated/vocab.ts`` is generated from
``openphysics/vocab.py``. If a ``Vocab`` changes without regenerating, or the
file is hand-edited, this test fails — vocabulary drift between the Python source
and the extension becomes a failing test rather than a silent divergence.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.vocab_codegen import render_vocab_ts

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GENERATED_TS = _REPO_ROOT / "openphysics-extension" / "src" / "generated" / "vocab.ts"


def test_generated_vocab_ts_matches_registry() -> None:
    assert _GENERATED_TS.exists(), f"missing generated file: {_GENERATED_TS}"
    committed = _GENERATED_TS.read_text(encoding="utf-8")
    assert committed == render_vocab_ts(), (
        "openphysics-extension/src/generated/vocab.ts is out of date.\n"
        "Run: python -P -m openphysics.vocab_codegen"
    )
