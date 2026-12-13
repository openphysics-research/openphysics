"""OpenPhysics hook registration for Claude Code (``.claude/settings.json``).

Writes the project-local hook entries Claude Code reads at session start,
Handlers:

- ``PreToolUse`` — ``pre_call`` (Layer-1 ``subagent_session_id`` injection on
  the attribution tools — see ``providers/_attribution.py``) and
  ``main_identity`` (observe-only main-thread identity capture on
  ``workflow.get_status``).
- ``PostToolUse`` — ``log_write`` (session-artifact + paper-notes bookkeeping).
- ``UserPromptSubmit`` — ``turn_start`` (main-thread turn liveness) and
  ``session_read_reminder`` (fresh-project read reminder).
- ``Stop`` — ``turn_end`` (main-thread turn liveness).
- ``SubagentStop`` — ``subagent_stop`` (advisory daemon completion notice).

Lives in the provider-adapter package (next to ``_write_claude_settings``,
which writes ``settings.local.json``) so the live compose/setup path can
register hooks without importing the ``adapters`` wrapper — that
wrapper imports *this* package, so the dependency direction stays
``adapters → providers``.
"""

from __future__ import annotations

import copy
import errno
import hashlib
import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from openphysics.errors import OpenPhysicsError
from openphysics.providers import _harness_files
from openphysics.providers._attribution import attribution_matcher_body


HARNESS_NAME = "claude_code"

_Result = TypeVar("_Result")


def load_json_object_or_refuse(path: Path, label: str) -> dict[str, Any]:
    """Parse the existing JSON object at ``path``, refusing on unparseable input.

    Returns ``{}`` when the file is absent. Raises ``OpenPhysicsError`` when
    the file exists but cannot be parsed — the harness-config writers merge
    into the user's file, so silently replacing a hand-edited-but-recoverable
    file (a stray trailing comma) would drop the user's other MCP servers /
    permissions / hooks — and, with a sentence of its own, when it holds
    valid JSON that is no object (a list, a string, a number), which the
    writers would otherwise replace. The message surfaces through the
    provider-setup path that runs the writer. A file it cannot read — one
    that is not a regular file, is larger than 16 MiB, is not UTF-8, or that
    the system refuses, a path it cannot inspect and a loop of links among
    them — and one nested deeper than the parser goes, is refused as one
    that cannot be parsed.
    """
    return _load_json_object(path, label)[0]


def json_file_absent(data: _harness_files.Cannot) -> bool:
    """Whether a read that failed found no file at the path, as the loader
    takes it: a loop of links is no absent file but one it refuses."""
    return (
        data.kind == _harness_files.ABSENT
        and getattr(data.error, "errno", None) != errno.ELOOP
    )


def _load_json_object(path: Path, label: str) -> tuple[dict[str, Any], bytes | None]:
    """:func:`load_json_object_or_refuse`'s object, and the bytes it was
    parsed from (``None`` for a file that is absent)."""
    data = _harness_files.read_bytes(path)
    if isinstance(data, _harness_files.Cannot):
        if json_file_absent(data):
            return {}, None
        raise _refusal(label) from data.error
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _refusal(label) from exc
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise _refusal(label) from exc
    if not isinstance(parsed, dict):
        raise _not_an_object(label)
    return parsed, data


#: What a person does about a file the loader refuses: the end of its
#: refusals, and the remedy of the readiness row over such a file.
FIX_THE_FILE = "Fix the file, then re-run Configure MCP."


def _refusal(label: str) -> OpenPhysicsError:
    return OpenPhysicsError(
        f"{label} isn't valid JSON, so OpenPhysics left it unchanged. {FIX_THE_FILE}"
    )


def _not_an_object(label: str) -> OpenPhysicsError:
    return OpenPhysicsError(
        f"{label} doesn't hold a JSON object, so OpenPhysics left it unchanged. {FIX_THE_FILE}"
    )


def update_json_object(
    path: Path,
    label: str,
    change: Callable[[dict[str, Any]], _Result],
    *,
    sort_keys: bool = False,
) -> tuple[_Result, bool]:
    """Make ``change`` to the JSON object in the Claude Code file at ``path``
    and write it there; answer what ``change`` answered, and whether the file
    was written.

    The object is loaded as :func:`load_json_object_or_refuse` loads it, with
    the bytes it was parsed from, and ``change`` edits it in place. Where the
    object is then what it was, nothing is written: no file is created or
    reformatted for it. Otherwise the object is dumped with an indent of two
    (``sort_keys`` for ``.claude/settings.json``), encoded as
    :func:`._harness_files.write_text` encodes a text, and put in the file's
    place while the file still holds the bytes it was loaded from
    (:func:`._harness_files.replace_bytes`); where it changed meanwhile — Claude
    Code writes ``.claude/settings.local.json`` itself — once more from a fresh
    load. Raises ``OpenPhysicsError`` for a file the loader refuses and the
    ``OSError`` of a write it cannot make.
    """
    for attempt in range(2):
        loaded, original = _load_json_object(path, label)
        before = copy.deepcopy(loaded)
        result = change(loaded)
        if loaded == before:
            return result, False
        encoded = _harness_files.encode_text(
            path, json.dumps(loaded, indent=2, sort_keys=sort_keys) + "\n"
        )
        if isinstance(encoded, _harness_files.Cannot):
            raise encoded.as_oserror()
        cannot = _harness_files.replace_bytes(path, encoded, expected=original)
        if cannot is None:
            return result, True
        if cannot.kind != _harness_files.CHANGED or attempt:
            raise cannot.as_oserror()
    raise AssertionError("unreachable")


# Hook registration matchers — the patterns rendered into
# ``.claude/settings.json``. The PreToolUse matcher is the alternation of every
# attribution tool's wire form, derived from the single canonical
# ``ATTRIBUTION_TOOL_IDS`` list (``providers/_attribution.py``) so it can never
# drift from the set of tools that consume ``subagent_session_id`` (the
# provider-readiness contract test pins that list against the live registry).
# Anthropic's tool-name regex ``[a-zA-Z0-9_-]{1,128}`` disallows dots, so Claude
# Code surfaces MCP tool names with ``.`` replaced by ``_`` (e.g. canonical
# ``comm.write_report`` → wire-name ``mcp__openphysics__comm_write_report``); the
# same form is emitted by ``_claude_mcp_tool_name`` in ``adapter.py``. Unanchored
# alternation, matched via ``re.match`` — every alternative shares the
# ``mcp__openphysics__`` prefix, so start-anchoring suffices.
_PRE_TOOL_USE_MATCHER = attribution_matcher_body()
_POST_TOOL_USE_MATCHER = "Write|Edit|NotebookEdit"
_SUBAGENT_STOP_MATCHER = ""
# Band 3 — main-thread liveness + identity. Identity is a *separate* PreToolUse
# entry scoped to ``workflow.get_status`` (observe-only; it must not get the
# input-injection of the ``comm_*`` entry). Liveness brackets the main thread's
# turn via ``UserPromptSubmit`` (start) and ``Stop`` (end), both unscoped.
_MAIN_IDENTITY_MATCHER = "mcp__openphysics__workflow_get_status"
_USER_PROMPT_SUBMIT_MATCHER = ""
_STOP_MATCHER = ""


def _hook_command(module: str) -> str:
    """Build the shell command Claude Code invokes for an OpenPhysics hook.

    Uses the daemon's own ``sys.executable`` so the hook runs under the
    same interpreter that has ``openphysics`` importable, mirroring the
    MCP-server spawn. Every Python subprocess OpenPhysics arranges is
    structurally pinned to
    the daemon's interpreter — there is no PATH fallback. The interpreter
    path is shell-quoted so paths containing spaces survive Claude Code's
    command parser.
    """
    return f"{shlex.quote(sys.executable)} -P -m {module} --harness {HARNESS_NAME}"


def hooks_settings_path(project_root: Path) -> Path:
    """``<project_root>/.claude/settings.json`` — the live settings file the
    OpenPhysics hook entries are merged into and read back from."""
    return project_root / ".claude" / "settings.json"


def write_claude_hooks_settings(project_root: Path) -> tuple[Path, str]:
    """Merge OpenPhysics hook entries into ``.claude/settings.json``.

    Returns ``(settings_path, sha256_hex)``, the hash of the settings as this
    writer dumps them. Idempotent: a file that already holds the entries is
    not written (:func:`update_json_object`).
    """
    settings_path, digest, _wrote = merge_claude_hooks_settings(project_root)
    return settings_path, digest


def merge_claude_hooks_settings(project_root: Path) -> tuple[Path, str, bool]:
    """:func:`write_claude_hooks_settings`, and whether the file was
    written."""
    settings_path = hooks_settings_path(project_root)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings, wrote = update_json_object(
        settings_path, ".claude/settings.json", _with_openphysics_hooks, sort_keys=True
    )
    payload = json.dumps(settings, indent=2, sort_keys=True) + "\n"
    return settings_path, hashlib.sha256(payload.encode("utf-8")).hexdigest(), wrote


def _with_openphysics_hooks(settings: dict[str, Any]) -> dict[str, Any]:
    """Merge the OpenPhysics hook entries into a parsed ``settings.json``, in
    place; answer it."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}

    # PreToolUse carries two OpenPhysics-owned entries: input-injection on the
    # attribution tools (``pre_call``) and observe-only identity capture on
    # ``workflow.get_status`` (``main_identity``). ``_merged_hook_entries`` keys
    # ownership by ``-m <module>``, so merging twice keeps both entries
    # side-by-side and replaces each in place on regeneration.
    pre_tool_use = _merged_hook_entries(
        hooks.get("PreToolUse"),
        matcher=_PRE_TOOL_USE_MATCHER,
        module="openphysics.hooks.pre_call",
    )
    pre_tool_use = _merged_hook_entries(
        pre_tool_use,
        matcher=_MAIN_IDENTITY_MATCHER,
        module="openphysics.hooks.main_identity",
    )
    hooks["PreToolUse"] = pre_tool_use
    hooks["PostToolUse"] = _merged_hook_entries(
        hooks.get("PostToolUse"),
        matcher=_POST_TOOL_USE_MATCHER,
        module="openphysics.hooks.log_write",
    )
    # UserPromptSubmit carries two OpenPhysics-owned entries: turn-start liveness
    # (turn_start) and the fresh-project read reminder (session_read_reminder). The
    # reminder is the only one that emits context; both are keyed by -m <module>, so
    # merging twice keeps them side-by-side and replaces each in place on regen.
    user_prompt_submit = _merged_hook_entries(
        hooks.get("UserPromptSubmit"),
        matcher=_USER_PROMPT_SUBMIT_MATCHER,
        module="openphysics.hooks.turn_start",
    )
    user_prompt_submit = _merged_hook_entries(
        user_prompt_submit,
        matcher=_USER_PROMPT_SUBMIT_MATCHER,
        module="openphysics.hooks.session_read_reminder",
    )
    hooks["UserPromptSubmit"] = user_prompt_submit
    hooks["Stop"] = _merged_hook_entries(
        hooks.get("Stop"),
        matcher=_STOP_MATCHER,
        module="openphysics.hooks.turn_end",
    )
    hooks["SubagentStop"] = _merged_hook_entries(
        hooks.get("SubagentStop"),
        matcher=_SUBAGENT_STOP_MATCHER,
        module="openphysics.hooks.subagent_stop",
    )
    settings["hooks"] = hooks
    return settings


def pre_call_hook_registered(project_root: Path) -> bool:
    """True when ``.claude/settings.json`` registers the ``pre_call`` PreToolUse
    hook on the OpenPhysics attribution tools (``providers/_attribution.py``).

    The ``pre_call`` hook injects the per-subagent ``subagent_session_id`` so
    parallel subagents route their reports, judgments, and prenodes to their own
    brief; without it those calls fall onto the sequential legacy slot and
    parallel subagents collide (or a prenode is written unattributed). Read-only;
    tolerant of a missing/garbled file (returns ``False`` rather than raising).
    """
    settings_path = hooks_settings_path(project_root)
    text = _harness_files.read_text(settings_path)
    if isinstance(text, _harness_files.Cannot):
        return False
    try:
        settings = json.loads(text)
    except (ValueError, RecursionError):
        return False
    if not isinstance(settings, dict):
        return False
    entries = (settings.get("hooks") or {}).get("PreToolUse")
    if not isinstance(entries, list):
        return False
    marker = "-m openphysics.hooks.pre_call"
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks") or []:
            if isinstance(hook, dict) and marker in str(hook.get("command") or ""):
                return True
    return False


#: What every OpenPhysics hook command carries, whichever module it runs and
#: whichever interpreter an install wrote: the retire pass removes a handler by
#: it.
OPENPHYSICS_HOOK_MODULE_PREFIX = "openphysics.hooks."


def openphysics_hook_events(settings: Any) -> list[str]:
    """The hook events in a parsed ``settings.json`` that carry an OpenPhysics
    handler, in file order; ``[]`` for a shape that holds none."""
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return []
    return [
        event
        for event, entries in hooks.items()
        if _merged_hook_entries(
            entries, module=OPENPHYSICS_HOOK_MODULE_PREFIX, remove=True
        )
        != entries
    ]


def remove_openphysics_hook_entries(project_root: Path) -> list[str]:
    """Take every OpenPhysics hook handler out of ``.claude/settings.json``,
    through the writer's own read-modify-write; return the events it changed.

    A handler is ours by the ``-m openphysics.hooks.`` marker in its command,
    never by the interpreter that runs it, so a moved install's handlers go
    too. An event list our removal empties goes, and ``hooks`` with it when
    nothing else is left in it; the file stays. Nothing is written when no
    handler of ours is there. Raises ``OpenPhysicsError`` on a file that does
    not parse, as the writer does, and ``OSError`` from the write.
    """
    settings_path = hooks_settings_path(project_root)
    if _harness_files.kind(settings_path).kind == _harness_files.ABSENT:
        return []

    def without_openphysics_hooks(settings: dict[str, Any]) -> list[str]:
        hooks = settings.get("hooks")
        if not isinstance(hooks, dict):
            return []
        changed: list[str] = []
        for event in list(hooks):
            entries = hooks[event]
            kept = _merged_hook_entries(
                entries, module=OPENPHYSICS_HOOK_MODULE_PREFIX, remove=True
            )
            if kept == entries:
                continue
            changed.append(event)
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if changed and not hooks:
            del settings["hooks"]
        return changed

    return update_json_object(
        settings_path, ".claude/settings.json", without_openphysics_hooks, sort_keys=True
    )[0]


def _merged_hook_entries(
    existing: Any, *, matcher: str = "", module: str, remove: bool = False
) -> Any:
    """Insert / replace OpenPhysics' hook handler in a Claude Code hook list.

    Ownership is keyed at the **handler** granularity, not the entry/group. Within
    every entry, a handler is OpenPhysics-owned when its command carries the
    ``-m <module>`` marker (matched by substring, not exact command, so a daemon
    interpreter-path change still replaces it in place). The fresh handler for this
    ``module`` is placed in the entry whose ``matcher`` equals ours, preserving any
    co-located foreign handlers in that entry; foreign handlers and other entries
    pass through untouched. Handler-level keying means a user handler co-located
    under our exact matcher is neither dropped (replace-wholesale) nor duplicated
    (append-foreign) — the two failure modes of entry-level ownership.

    ``remove`` is the retire pass's mode: every handler carrying the marker is
    stripped and nothing is placed, ``module`` being the marker's module name
    or a prefix of it and ``matcher`` unused. An entry that held only our
    handlers goes; every other entry passes through as it was — an entry of
    ours with foreign handlers beside them keeps those, and an entry that is
    not an object, or whose ``hooks`` is not a list, is the user's and stays
    where it is. A value that is not a list comes back unchanged.
    """
    owner_marker = f"-m {module}"

    def is_ours(hook: Any) -> bool:
        return isinstance(hook, dict) and owner_marker in str(hook.get("command") or "")

    if remove:
        if not isinstance(existing, list):
            return existing
        remaining: list[Any] = []
        for entry in existing:
            entry_hooks = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(entry_hooks, list):
                remaining.append(entry)
                continue
            kept = [h for h in entry_hooks if not is_ours(h)]
            if len(kept) == len(entry_hooks):
                remaining.append(entry)
            elif kept:
                remaining.append({**entry, "hooks": kept})
            # else: the entry held only our handlers -> drop it.
        return remaining

    command = _hook_command(module)
    new_hook: dict[str, Any] = {"type": "command", "command": command}

    if not isinstance(existing, list):
        return [{"matcher": matcher, "hooks": [new_hook]}]

    merged: list[dict[str, Any]] = []
    placed = False
    for entry in existing:
        if not isinstance(entry, dict):
            continue
        entry_hooks = entry.get("hooks")
        # Strip only *our* module's handlers; keep foreign handlers and any other
        # OpenPhysics module's handlers (PreToolUse carries pre_call + main_identity
        # as separate matchers, each merged on its own pass).
        kept = [h for h in (entry_hooks or []) if not is_ours(h)]
        if entry.get("matcher") == matcher and not placed:
            # Our matcher group: re-add the fresh handler alongside foreign ones.
            merged.append({**entry, "hooks": [new_hook, *kept]})
            placed = True
        elif kept:
            # A different group, or a duplicate of our matcher already handled:
            # preserve it only if foreign handlers remain after the strip.
            merged.append({**entry, "hooks": kept})
        # else: the entry held only our handler(s) for this module -> drop it.
    if not placed:
        merged.append({"matcher": matcher, "hooks": [new_hook]})
    return merged
