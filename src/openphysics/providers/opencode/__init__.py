"""OpenCode provider adapter package.

OpenCode 1 and OpenCode 2 are two implementations behind this one provider.
The modules here are the OpenCode 1 implementation and the code both majors
share; ``v2`` holds the OpenCode 2 implementation, which the registered
:class:`OpenCodeAdapter` constructs when the installed OpenCode is 2.x. One
module per concern, so the harness's several surfaces can be worked on without
contending for a single file:

- ``adapter`` — :class:`OpenCodeAdapter`: capabilities, the render pass, and
  the contract methods, each delegating to the module that owns its concern.
- ``probe`` — the guarded ``opencode`` subcommands and the installed-version
  memo the implementation is selected from.
- ``render`` — the bytes of every native artifact (agents, skills, root
  guidance) plus the pointer substitution.
- ``config`` — the two keys the adapter owns in ``.opencode/opencode.json``,
  and the helpers that read and remove either major's OpenPhysics entries.
- ``hooks_settings`` — the packaged plugin shim and the hook-firing surface.
- ``transcripts`` — observation over OpenCode's session database.
- ``readiness`` — readiness rows, setup actions, and the coexistence sweep.

External callers import through the package surface, e.g.
``from openphysics.providers.opencode import OpenCodeAdapter``.
"""

from __future__ import annotations

from .adapter import OpenCodeAdapter, main_agent_name
from .render import MAIN_AGENT_NAME, opencode_skill_stem, opencode_tool_name


__all__ = (
    "OpenCodeAdapter",
    "MAIN_AGENT_NAME",
    "main_agent_name",
    "opencode_skill_stem",
    "opencode_tool_name",
)
