"""Claude Code provider adapter package.

The 1,749-line ``providers/claude_code.py`` monolith was split into a
package whose three sibling modules hold related code by concern:

- ``adapter`` — the :class:`ClaudeCodeAdapter` class plus rendering
  helpers and module-level constants used by render and capability
  resolution.
- ``transcripts`` — transcript-parsing module constants + the scored
  candidate dataclass; the transcript-handling methods themselves
  remain on the class because they reference adapter-wide state.
- ``setup_actions`` — CLAUDE.md ``@``-import management used by
  ``run_setup_action``.

External callers should keep importing through the package surface,
e.g. ``from openphysics.providers.claude_code import ClaudeCodeAdapter``.
"""

from __future__ import annotations

from .adapter import (
    ClaudeCodeAdapter,
    _COLOR_PALETTE,
    _agent_color,
    _check_role_color_collisions,
)
from .setup_actions import OPENPHYSICS_CLAUDE_MD_IMPORT


__all__ = (
    "ClaudeCodeAdapter",
    "_COLOR_PALETTE",
    "_agent_color",
    "_check_role_color_collisions",
    "OPENPHYSICS_CLAUDE_MD_IMPORT",
)
