"""Project the vocabulary registry into generated source artifacts.

Two consumers cannot import the Python registry directly and so keep generated,
committed copies of the controlled vocabularies:

* ``openphysics-extension/src/generated/vocab.ts`` — string-union types, member
  arrays, and defaults for the VS Code extension.
* ``openphysics/_vocab_literals.py`` — ``typing.Literal`` aliases re-exported by
  the backend modules that annotate against them, so their annotation sites are
  unchanged.

Regenerate both with ``python -P -m openphysics.vocab_codegen``; a contract test
asserts each committed file is fresh, so a hand edit or a forgotten regeneration
fails the suite rather than drifting silently.

The SQL ``CHECK`` clauses and the tool-description enum strings are not generated
files — Python consumers import the registry and call ``Vocab.sql_check`` /
``Vocab.choices`` directly at their use sites.

Run ``python -P -m openphysics.vocab_codegen`` to write the files, or
``python -P -m openphysics.vocab_codegen --check`` to verify they are up to date.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .vocab import ALL_VOCABS, REGISTRY, Vocab

_TS_HEADER = (
    "// Generated from openphysics/vocab.py. Do not edit by hand.\n"
    "// Regenerate: python -P -m openphysics.vocab_codegen\n"
)
_PY_HEADER = (
    "# Generated from openphysics/vocab.py. Do not edit by hand.\n"
    "# Regenerate: python -P -m openphysics.vocab_codegen\n"
)

_TS_REL_PATH = Path("openphysics-extension/src/generated/vocab.ts")
_LITERALS_REL_PATH = Path("src/openphysics/_vocab_literals.py")

# Generated ``Literal`` alias name -> registry vocab name. The names are the
# aliases the backend modules previously declared by hand, so importers and
# annotation sites stay untouched.
_LITERAL_ALIASES: tuple[tuple[str, str], ...] = (
    ("Actor", "actor"),
    ("Status", "node_status"),
    ("ReviewState", "review_state"),
    ("FlagSource", "flag_source"),
    ("DraftResolutionState", "draft_resolution"),
    ("AttributionStatus", "attribution_confidence"),
    ("ReadinessStatus", "readiness_status"),
    ("ReadinessSeverity", "readiness_severity"),
    ("TargetState", "target_state"),
    ("TargetType", "target_type"),
    ("CommunicationsKind", "communications_kind"),
    ("SessionKind", "session_kind"),
)


# --- TypeScript ----------------------------------------------------------


def _type_name(vocab: Vocab) -> str:
    return "".join(part.capitalize() for part in vocab.name.split("_"))


def _const_prefix(vocab: Vocab) -> str:
    return vocab.name.upper()


def _render_ts_block(vocab: Vocab) -> str:
    type_name = _type_name(vocab)
    prefix = _const_prefix(vocab)
    members = ", ".join(f'"{m}"' for m in vocab.members)
    lines = [
        vocab.ts_union(type_name),
        f"export const {prefix}_MEMBERS = [{members}] as const;",
    ]
    if vocab.default is not None:
        lines.append(f'export const {prefix}_DEFAULT: {type_name} = "{vocab.default}";')
    return "\n".join(lines)


def render_vocab_ts(vocabs: tuple[Vocab, ...] = ALL_VOCABS) -> str:
    """Render the full generated TypeScript module for the given vocabularies."""
    blocks = [_TS_HEADER, *(_render_ts_block(vocab) for vocab in vocabs)]
    return "\n\n".join(blocks) + "\n"


# --- Python Literals -----------------------------------------------------


def _render_py_literal(name: str, members: tuple[str, ...]) -> str:
    body = ", ".join(f'"{m}"' for m in members)
    return f"{name} = Literal[{body}]"


def render_vocab_literals() -> str:
    """Render the backend's generated ``Literal`` alias module."""
    lines = [
        _render_py_literal(name, REGISTRY[vocab_name].members)
        for name, vocab_name in _LITERAL_ALIASES
    ]
    body = "\n".join(lines)
    return (
        f"{_PY_HEADER}"
        '"""Python ``Literal`` aliases projected from the vocabulary registry."""\n'
        "\n"
        "from typing import Literal\n"
        "\n"
        f"{body}\n"
    )


# --- Generation driver ---------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _generated_targets() -> tuple[tuple[Path, str], ...]:
    root = _repo_root()
    return (
        (root / _TS_REL_PATH, render_vocab_ts()),
        (root / _LITERALS_REL_PATH, render_vocab_literals()),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate the artifacts projected from the vocabulary registry."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any committed artifact would change; do not write.",
    )
    args = parser.parse_args(argv)

    stale: list[Path] = []
    for target, rendered in _generated_targets():
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if args.check:
            if current != rendered:
                stale.append(target)
            continue
        if current == rendered:
            print(f"up to date: {target}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
        print(f"Wrote {target}")

    if args.check and stale:
        for target in stale:
            print(f"generated artifact is out of date: {target}", file=sys.stderr)
        print("Run: python -P -m openphysics.vocab_codegen", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
