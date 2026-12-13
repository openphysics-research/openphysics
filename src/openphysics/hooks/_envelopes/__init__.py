"""Per-harness envelope translators.

Each module exposes:

- ``translate(raw_stdin_json) -> NormalizedEnvelope``
- ``pre_call_strategy() -> Literal["updated_input", "noop"]`` — declares
  whether the harness supports Layer-1 input injection. ``noop`` is the
  serial-dispatch fallback for a strictly-sequential, id-less harness; the
  PreToolUse hook is effectively skipped and the MCP server's id-less
  (``seq:``-keyed) binding slot covers attribution.

``pre_call.py`` and ``log_write.py`` dispatch via ``--harness <name>``.
"""

from __future__ import annotations

import sys
from importlib import import_module
from types import ModuleType


def load_translator(harness: str) -> ModuleType | None:
    """Import the translator for ``harness``, or ``None`` if there is none.

    A settings file naming a retired harness must not make the hook exit
    nonzero on every call. Hooks always exit 0, so an unknown harness is a
    no-op rather than an error.

    Only the translator module's *own* absence is an unknown harness. A
    ``ModuleNotFoundError`` naming anything else comes from a dependency missing
    inside a translator that does exist, which is a real breakage: swallowing it
    would silently disable the load-bearing PreToolUse hook and look identical to
    a harness nobody supports. Those propagate.
    """
    name = f"openphysics.hooks._envelopes.{harness}"
    try:
        return import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            return None
        raise


def load_translator_or_report(harness: str) -> ModuleType | None:
    """``load_translator``, with a broken translator reported instead of raised.

    Hooks exit 0 always, so a hook's ``main`` cannot let the re-raised breakage
    escape. This keeps the two cases distinguishable where it matters — an
    unknown harness is silent, a broken translator says so on stderr — while the
    process still exits 0 either way.
    """
    try:
        return load_translator(harness)
    except Exception as exc:  # pragma: no cover - exercised via the hook mains
        print(
            f"openphysics: harness translator {harness!r} failed to import: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None
