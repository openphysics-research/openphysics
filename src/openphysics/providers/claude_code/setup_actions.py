"""Claude Code setup-action helpers.

The CLAUDE.md ``@``-import management helpers live here, out of the
adapter module. The setup-action workflow itself remains on
:class:`ClaudeCodeAdapter` in ``adapter.py``; these helpers are the
on-disk-only pieces that the action performs.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..root_guidance import appended_block, in_host_ending, rewrite_exact, user_rules_seed
from .hooks_settings import update_json_object

# Path Claude Code resolves the ``@``-import against (relative to the project
# root, matching Claude Code's documented import resolution).
OPENPHYSICS_CLAUDE_MD_IMPORT = "@.openphysics/generated/claude_code/CLAUDE.md"

_OPENPHYSICS_IMPORT_BLOCK_HEADER = (
    "<!-- openphysics: managed import (do not edit this block) -->"
)
_OPENPHYSICS_IMPORT_BLOCK_FOOTER = "<!-- openphysics: end managed import -->"

def has_openphysics_import(text: str) -> bool:
    """Return whether the given CLAUDE.md text already imports the
    OpenPhysics bundle.

    Tolerant of leading/trailing whitespace on the line; a bare reference
    (without our managed-block markers) still counts so users can
    hand-roll the line themselves and skip the setup action.
    """
    target = OPENPHYSICS_CLAUDE_MD_IMPORT.strip()
    for line in text.splitlines():
        if line.strip() == target:
            return True
    return False


def ensure_claude_md_import(project_root: Path) -> tuple[Path, bool]:
    """Idempotently add the OpenPhysics ``@``-import to the project-root
    CLAUDE.md.

    - If the file does not exist, create it with a seeded USER RULES region
      followed by the managed import block, in the host's line ending.
    - If the file exists and already references the import, leave it alone.
    - Otherwise append a clearly-marked managed block in the file's line
      ending (:func:`..root_guidance.appended_block`). Existing user content
      is preserved byte for byte.

    The USER RULES region is seeded only on fresh creation and lives outside
    the managed block, so subsequent regeneration never touches it (an
    already-imported file short-circuits above; an append preserves prior
    content). Returns ``(path, changed)``.

    The file is read and written through the harness-file module, through a
    link as in place, and replaced only while it holds what was read
    (:func:`..root_guidance.rewrite_exact`). A file it cannot read or write
    raises an ``OSError`` whose ``strerror`` is the reason: the operating
    system's, the codec's message for a file that is not UTF-8, or the words
    for one that is not a regular file, is larger than 16 MiB or changed
    meanwhile. An absent file is created.
    """
    claude_md_path = project_root / "CLAUDE.md"
    block = (
        f"{_OPENPHYSICS_IMPORT_BLOCK_HEADER}\n"
        f"{OPENPHYSICS_CLAUDE_MD_IMPORT}\n"
        f"{_OPENPHYSICS_IMPORT_BLOCK_FOOTER}"
    )
    changed = [False]

    def edit(current: str | None) -> str | None:
        existing = current or ""
        changed[0] = False
        if has_openphysics_import(existing):
            return None
        changed[0] = True
        if existing.strip():
            return appended_block(existing, block)
        # Fresh (or whitespace-only) file: seed the durable, user-owned USER
        # RULES region above the managed import so the user has an obvious place
        # for their own rules. Mirrors the root guidance writer's seed.
        return in_host_ending(user_rules_seed() + "\n" + block + "\n")

    cannot = rewrite_exact(claude_md_path, edit)
    if cannot is not None:
        raise cannot.as_oserror()
    return claude_md_path, changed[0]



# --- the retire pass's removals --------------------------------------------

#: The ``.mcp.json`` server key the setup action writes.
MCP_JSON_SERVER_KEY = "openphysics"

#: The two strings the setup action writes into ``.claude/settings.local.json``:
#: the server's enablement and the rule that pre-approves its tools.
SETTINGS_LOCAL_SERVER = "openphysics"
SETTINGS_LOCAL_ALLOW_RULE = "mcp__openphysics"


def mcp_json_path(project_root: Path) -> Path:
    return project_root / ".mcp.json"


def settings_local_path(project_root: Path) -> Path:
    return project_root / ".claude" / "settings.local.json"


def settings_local_entries(settings: Any) -> list[str]:
    """The OpenPhysics strings a parsed ``settings.local.json`` carries, each
    named by the key it sits under."""
    if not isinstance(settings, dict):
        return []
    names: list[str] = []
    enabled = settings.get("enabledMcpjsonServers")
    if isinstance(enabled, list) and SETTINGS_LOCAL_SERVER in enabled:
        names.append(f'enabledMcpjsonServers "{SETTINGS_LOCAL_SERVER}"')
    permissions = settings.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if isinstance(allow, list) and SETTINGS_LOCAL_ALLOW_RULE in allow:
        names.append(f'permissions.allow "{SETTINGS_LOCAL_ALLOW_RULE}"')
    return names


def remove_mcp_json_server(
    project_root: Path, *, is_ours: Callable[[Any], bool]
) -> bool:
    """Take ``mcpServers.openphysics`` out of ``.mcp.json`` when ``is_ours``
    accepts it, through the setup action's own read-modify-write; return
    whether it was taken.

    ``mcpServers`` goes with it when our removal empties it; the file stays.
    Raises ``OpenPhysicsError`` on a file that does not parse, as the writer
    does, and ``OSError`` from the write.
    """

    def without_server(config: dict[str, Any]) -> bool:
        servers = config.get("mcpServers")
        if not isinstance(servers, dict) or not is_ours(servers.get(MCP_JSON_SERVER_KEY)):
            return False
        del servers[MCP_JSON_SERVER_KEY]
        if not servers:
            del config["mcpServers"]
        return True

    return update_json_object(mcp_json_path(project_root), ".mcp.json", without_server)[0]


def remove_settings_local_entries(project_root: Path) -> list[str]:
    """Take the two OpenPhysics strings out of ``.claude/settings.local.json``,
    through the setup action's own read-modify-write; return the ones taken.

    A list our removal empties goes, and ``permissions`` with it when nothing
    else is left in it; the file stays. Nothing is written when neither string
    is there. Raises as :func:`remove_mcp_json_server` does.
    """

    def without_entries(settings: dict[str, Any]) -> list[str]:
        names = settings_local_entries(settings)
        if not names:
            return []
        enabled = settings.get("enabledMcpjsonServers")
        if isinstance(enabled, list) and SETTINGS_LOCAL_SERVER in enabled:
            kept = [value for value in enabled if value != SETTINGS_LOCAL_SERVER]
            if kept:
                settings["enabledMcpjsonServers"] = kept
            else:
                del settings["enabledMcpjsonServers"]
        permissions = settings.get("permissions")
        allow = permissions.get("allow") if isinstance(permissions, dict) else None
        if isinstance(allow, list) and SETTINGS_LOCAL_ALLOW_RULE in allow:
            kept = [value for value in allow if value != SETTINGS_LOCAL_ALLOW_RULE]
            if kept:
                permissions["allow"] = kept
            else:
                del permissions["allow"]
                if not permissions:
                    del settings["permissions"]
        return names

    return update_json_object(
        settings_local_path(project_root), ".claude/settings.local.json", without_entries
    )[0]
