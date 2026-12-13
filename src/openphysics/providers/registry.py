"""Registry of the provider adapters keyed by ``provider_name``.

The single source for which agent-harness providers exist. The vocabulary
registry's ``provider`` members, the CLI ``--provider`` / ``--harness`` choices,
and the daemon's adapter factory all read from here, so adding a provider is a
matter of registering its adapter class once.

Adapter classes are imported lazily inside the accessors so importing this
module stays cheap and free of import cycles.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import ProviderAdapter


def _adapter_classes() -> tuple[type[ProviderAdapter], ...]:
    from .claude_code import ClaudeCodeAdapter
    from .codex import CodexAdapter
    from .opencode import OpenCodeAdapter

    return (ClaudeCodeAdapter, CodexAdapter, OpenCodeAdapter)


def provider_adapter_classes() -> dict[str, type[ProviderAdapter]]:
    """Map each registered ``provider_name`` to its adapter class."""
    return {cls.provider_name: cls for cls in _adapter_classes()}


def provider_names() -> tuple[str, ...]:
    """The registered provider identifiers, in declaration order."""
    return tuple(cls.provider_name for cls in _adapter_classes())
