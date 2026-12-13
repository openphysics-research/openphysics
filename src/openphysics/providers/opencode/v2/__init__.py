"""The OpenCode 2 implementation of the OpenCode provider.

OpenCode 1 and OpenCode 2 are two implementations behind the one registered
``opencode`` provider. The parent package is the OpenCode 1 implementation and
the code both share; this package holds the OpenCode 2 form of each surface its
OpenCode 1 namesake owns, and imports from that namesake whatever is the same on
both majors:

- ``adapter`` — :class:`OpenCode2Adapter`, the subclass the registered
  :class:`~openphysics.providers.opencode.OpenCodeAdapter` constructs when the
  installed OpenCode is 2.x; it sets the class-level seams to this package's
  modules and notes.
- ``config`` — ``mcp.servers.openphysics`` and the ``plugins`` entry in
  ``.opencode/opencode.json``.
- ``hooks_settings`` — the packaged plugin directory and its registration.
- ``render`` — root guidance in ``AGENTS.md`` always.
- ``readiness`` — the OpenCode 2 readiness rows and setup actions.
- ``transcripts`` — the session reader over ``session_v2`` / ``session_message``,
  and over a session found only in the OpenCode 1 tables.

Nothing outside the selection imports this package, so listing the providers
never loads it.
"""
