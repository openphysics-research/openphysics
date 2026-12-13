"""OpenPhysics hook registration for Codex (``~/.codex/config.toml``).

Writes the Codex hook entries that route OpenPhysics MCP write tools through the
Layer-1 attribution hook (``hooks/pre_call.py``) and on-disk writes through
``hooks/log_write.py``, plus the advisory/liveness hooks — ``main_identity``
(main-thread identity on ``workflow.get_status``), ``turn_start`` / ``turn_end``
(main-thread turn liveness), and ``subagent_stop`` (subagent-completion notice).
Every hook is invoked with ``--harness codex``.

Lives in the provider-adapter package (next to ``CodexAdapter``) so the live
compose/setup path registers hooks without importing the ``adapters`` wrapper —
the same provider-owns-the-render-contract split applied to Claude Code in
``providers/claude_code/hooks_settings.py``. Codex config is a global singleton
(``~/.codex/config.toml``); only the registration *location* differs from Claude
Code's project-local ``.claude/settings.json``.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from . import _harness_files, codex_toml
from ._attribution import attribution_matcher_body
from .codex_global_config import apply_global_config
from .codex_paths import resolve_codex_paths


HARNESS_NAME = "codex"

# Substring uniquely identifying the OpenPhysics pre_call hook command.
_PRE_CALL_MARKER = "-m openphysics.hooks.pre_call"


# Hook registration matchers — patterns the Codex adapter renders into
# ``~/.codex/config.toml``. The PreToolUse matcher is the alternation of every
# attribution tool's wire form, derived from the single canonical
# ``ATTRIBUTION_TOOL_IDS`` list (``providers/_attribution.py``) so it can never
# drift from the set of tools that consume ``subagent_session_id`` (the
# provider-readiness contract test pins that list against the live registry).
# Anthropic's tool-name regex ``[a-zA-Z0-9_-]{1,128}`` disallows dots, so
# harnesses surface MCP tool names with ``.`` replaced by ``_`` (e.g. canonical
# ``comm.write_report`` → wire-name ``mcp__openphysics__comm_write_report``) —
# the same form the Claude Code allowlist generator emits via
# ``_claude_mcp_tool_name`` in ``providers/claude_code/adapter.py``.
#
# Per `developers.openai.com/codex/hooks`, ``matcher`` is a regex and
# unanchored patterns substring-match. The ``^(...)$`` anchoring prevents
# ``Write`` from matching ``mcp__openphysics__comm_write_report`` (substring
# collision on the trailing ``write``).
_PRE_TOOL_USE_MATCHER = f"^({attribution_matcher_body()})$"
# Codex's file tool is ``apply_patch``. Its source at ``rust-v0.167.2``
# (``core/src/tools/hook_names.rs``) gives it the hook name ``apply_patch`` and
# the aliases ``Write`` and ``Edit``, which a matcher may name; this matcher
# reaches it through those two aliases.
_POST_TOOL_USE_MATCHER = "^(Write|Edit|NotebookEdit)$"

# Band 3 — main-thread liveness + identity (advisory). ``main_identity``
# is a *second* ``PreToolUse`` entry scoped to ``workflow.get_status`` (observe-only
# — it must not take ``pre_call``'s input-injection). ``turn_start`` / ``turn_end``
# bracket the main thread's turn: Codex ignores their matcher
# (``UserPromptSubmit`` / ``Stop`` are matcher-free — ``hooks/src/lib.rs:32-46``),
# so the value is inert. ``subagent_stop`` fires on *every* subagent stop (an empty
# matcher is match-all — ``hooks/src/events/common.rs:157``); the daemon resolves
# the brief from ``agent_sessions.brief_id`` and owns the terminal verdict, so the
# hook needs no agent-type scoping. All four self-gate on ``.openphysics`` presence
# (``_post.post_to_daemon`` / ``subagent_stop``'s ``paths.exists()``), so a global
# registration is inert outside an OpenPhysics workspace.
_MAIN_IDENTITY_MATCHER = "^mcp__openphysics__workflow_get_status$"
_USER_PROMPT_SUBMIT_MATCHER = ""
_STOP_MATCHER = ""
_SUBAGENT_STOP_MATCHER = ""

_OPENPHYSICS_HOOK_OWNER_PREFIX = "-m openphysics.hooks."


def _hook_command(module: str) -> str:
    """Build the shell command Codex invokes for an OpenPhysics hook.

    Mirrors the Claude Code adapter: pins ``sys.executable`` so the hook
    runs under the daemon's interpreter, with shell-quoting so paths
    containing spaces survive
    Codex's command parser.
    """
    return f"{shlex.quote(sys.executable)} -P -m {module} --harness {HARNESS_NAME}"


def _read_config(codex_home: Path | None) -> dict[str, Any] | None:
    """``~/.codex/config.toml`` parsed through the editor's guarded read, or
    ``None`` for a file that is missing or that the read refuses (one over the
    size cap, not UTF-8, not valid TOML, or holding a key past the cost
    guard's bounds)."""
    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    try:
        return codex_toml.read_toml_file(config_path)
    except codex_toml.CodexTomlRefused:
        return None


def openphysics_hooks() -> list[tuple[str, str, str]]:
    """The OpenPhysics hooks as ``(event, matcher, command)``, in the order
    they are registered: the two attribution hooks and the four
    advisory/liveness hooks."""
    return [
        ("PreToolUse", _PRE_TOOL_USE_MATCHER, _hook_command("openphysics.hooks.pre_call")),
        (
            "PreToolUse",
            _MAIN_IDENTITY_MATCHER,
            _hook_command("openphysics.hooks.main_identity"),
        ),
        ("PostToolUse", _POST_TOOL_USE_MATCHER, _hook_command("openphysics.hooks.log_write")),
        (
            "UserPromptSubmit",
            _USER_PROMPT_SUBMIT_MATCHER,
            _hook_command("openphysics.hooks.turn_start"),
        ),
        ("Stop", _STOP_MATCHER, _hook_command("openphysics.hooks.turn_end")),
        (
            "SubagentStop",
            _SUBAGENT_STOP_MATCHER,
            _hook_command("openphysics.hooks.subagent_stop"),
        ),
    ]


def hooks_edit() -> codex_toml.BoundOperation:
    """The hooks write :func:`write_codex_hooks_settings` makes, bound for
    :func:`~openphysics.providers.codex_toml.apply` and
    :func:`~openphysics.providers.codex_toml.can_apply`."""
    return codex_toml.bind(codex_toml.set_hook_tables, openphysics_hooks())


def write_codex_hooks_settings(*, codex_home: Path | None = None) -> tuple[Path, str]:
    """Register the OpenPhysics hooks in ``~/.codex/config.toml``.

    Returns ``(config_path, sha256_hex)`` of the file as it then stands.
    Idempotent: a second call leaves the file byte-identical. Foreign hook
    entries (anything not dispatching to one of our hook modules) are kept
    as they are, so users may add their own hooks alongside ours, and so are
    the ``[hooks.state]`` approval records.

    Per `developers.openai.com/codex/hooks`, hooks live in nested
    ``[[hooks.<EVENT>]]`` + ``[[hooks.<EVENT>.hooks]]`` array-of-tables;
    the inner array carries one ``type = "command"`` handler per entry. The
    edit is the Codex TOML editor's hooks operation
    (:func:`~openphysics.providers.codex_toml.set_hook_tables`), which raises
    :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for an edit it
    will not make, with the file as it stood.
    """
    config_path, _wrote, text = register_codex_hooks(codex_home=codex_home)
    return config_path, hashlib.sha256(text.encode("utf-8")).hexdigest()


def register_codex_hooks(*, codex_home: Path | None = None) -> tuple[Path, bool, str]:
    """The write :func:`write_codex_hooks_settings` makes, answering
    ``(config_path, wrote, text)`` as the editor answers it: whether the file
    was written, and the text it then holds. Raises
    :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for an edit the
    editor will not make."""
    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    wrote, text = apply_global_config(config_path, hooks_edit())
    return config_path, wrote, text


def ensure_codex_hooks_settings(
    *, codex_home: Path | None = None
) -> tuple[Path, str]:
    """Register the Codex hooks only when they are not already present.

    ``~/.codex/config.toml`` is a **global** cross-project user file, so the
    compose path must not rewrite it on every recompose (compose runs at startup
    and on settings changes, and ``openphysics adapters --check`` runs a
    nominally read-only double pass). This reads-then-writes: when the full
    OpenPhysics hook set — the ``pre_call`` attribution hook *and* the four
    advisory/liveness hooks — is already registered it is a no-op (returns the
    current file's path + content hash); otherwise it writes the full set via
    :func:`write_codex_hooks_settings`, so a config that predates a hook
    self-heals on its next compose and then no-ops. Older generated commands
    lacking ``-P`` stay in place until the explicit setup action rewrites them
    and the person approves the updated commands in Codex.

    Returns ``(config_path, sha256_hex)`` of the on-disk file either way, so the
    caller's stale-detection hash stays meaningful.
    """
    paths = resolve_codex_paths(codex_home=codex_home)
    config_path = paths.config_path
    if legacy_hook_launches(codex_home=codex_home) or (
        pre_call_hook_registered(codex_home=codex_home)
        and advisory_hooks_registered(codex_home=codex_home)
    ):
        digest = _harness_files.file_hash(config_path)
        if isinstance(digest, _harness_files.Cannot):
            digest = hashlib.sha256(b"").hexdigest()
        return config_path, digest
    return write_codex_hooks_settings(codex_home=codex_home)


def pre_call_hook_registered(*, codex_home: Path | None = None) -> bool:
    """True when ``~/.codex/config.toml`` registers the ``pre_call`` PreToolUse
    hook on the OpenPhysics attribution tools (``providers/_attribution.py``).

    Without it, the per-subagent ``subagent_session_id`` is never injected, so
    parallel Codex subagents route their reports, judgments, and prenodes to
    whichever brief was bound last (collision), or a prenode is written
    unattributed. Read-only; tolerant of a missing/garbled config (returns
    ``False`` rather than raising). Scoped to a ``PreToolUse`` handler command —
    not a whole-file substring — so the marker appearing in a comment or a
    ``PostToolUse`` handler does not count as registered.
    """
    config = _read_config(codex_home)
    if config is None:
        return False
    hooks = config.get("hooks")
    pre_entries = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    if not isinstance(pre_entries, list):
        return False
    for entry in pre_entries:
        if not isinstance(entry, dict):
            continue
        handlers = entry.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            if isinstance(handler, dict) and _PRE_CALL_MARKER in str(
                handler.get("command") or ""
            ):
                return True
    return False


# Substrings uniquely identifying each advisory/liveness hook command.
_ADVISORY_HOOK_MARKERS = (
    "-m openphysics.hooks.main_identity",
    "-m openphysics.hooks.turn_start",
    "-m openphysics.hooks.turn_end",
    "-m openphysics.hooks.subagent_stop",
)


def _all_hook_commands(config: dict[str, Any]) -> list[str]:
    """Every hook handler ``command`` string across all events in a parsed config.

    Skips the ``[hooks.state]`` trust table (a dict, not an event array) and any
    other non-array ``hooks.*`` value, so only real handler commands are returned.
    """
    commands: list[str] = []
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return commands
    for entries in hooks.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            handlers = entry.get("hooks")
            if not isinstance(handlers, list):
                continue
            for handler in handlers:
                if isinstance(handler, dict) and isinstance(handler.get("command"), str):
                    commands.append(handler["command"])
    return commands


def legacy_hook_launches(*, codex_home: Path | None = None) -> bool:
    """Whether a generated global hook still uses its pre-safe-path command."""
    config = _read_config(codex_home)
    if config is None:
        return False
    tails = {tuple(shlex.split(command)[2:]) for _, _, command in openphysics_hooks()}
    for command in _all_hook_commands(config):
        try:
            argv = shlex.split(command)
        except ValueError:
            continue
        if tuple(argv[1:]) in tails:
            return True
    return False


def advisory_hooks_registered(*, codex_home: Path | None = None) -> bool:
    """True when ``~/.codex/config.toml`` registers all four advisory/liveness hooks
    (``main_identity``, ``turn_start``, ``turn_end``, ``subagent_stop``).

    These are non-load-bearing — identity and completion degrade to a backstop
    (identity backfill, the durable ``agent_sessions.brief_id`` completion path), and
    turn-liveness has no backstop but is purely cosmetic (a stale presence dot, no
    state or gate) — so the readiness row they feed warns, never blocks. Read-only;
    tolerant of a missing/garbled config (returns ``False`` rather than raising)."""
    config = _read_config(codex_home)
    if config is None:
        return False
    commands = _all_hook_commands(config)
    return all(
        any(marker in command for command in commands)
        for marker in _ADVISORY_HOOK_MARKERS
    )


# Codex records per-handler approval in ``[hooks.state]`` under the key
# ``"<defining-config-path>:<event>:<entry_index>:<handler_index>"``. Registration
# tables name events in CamelCase; state keys use snake_case.
_STATE_EVENT_LABELS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit",
    "Stop": "stop",
    "SubagentStop": "subagent_stop",
    "PermissionRequest": "permission_request",
    "PreCompact": "pre_compact",
    "PostCompact": "post_compact",
    "SessionStart": "session_start",
    "SubagentStart": "subagent_start",
}

# Codex ignores the matcher on these events and hashes the handler as if none
# were declared, so a matcher written here must be dropped before hashing.
_MATCHER_FREE_EVENTS = frozenset({"UserPromptSubmit", "Stop"})

# Codex's own default when a handler declares no ``timeout``.
_DEFAULT_HOOK_TIMEOUT_SEC = 600


def _canonical_json_value(value: Any) -> Any:
    """Recursively sort mapping keys, matching Codex's canonical-JSON pass."""
    if isinstance(value, dict):
        return {key: _canonical_json_value(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_canonical_json_value(item) for item in value]
    return value


def _handler_trust_hash(*, event: str, matcher: Any, handler: dict[str, Any]) -> str:
    """The ``trusted_hash`` Codex computes for one command handler.

    Codex hashes a normalized, config-derived *identity* rather than the config
    text, so the same hook written in TOML or JSON converges on one trust
    identity: the event label plus the handler's matcher group, reduced to this
    single handler with its timeout defaulted and its Windows-command and
    prompt/agent variants dropped. That structure is rendered to canonical JSON
    (mapping keys sorted, no whitespace) and SHA-256'd.
    """
    timeout = handler.get("timeout")
    if not isinstance(timeout, int) or isinstance(timeout, bool):
        timeout = _DEFAULT_HOOK_TIMEOUT_SEC
    normalized: dict[str, Any] = {
        "type": "command",
        "command": handler.get("command"),
        "timeout": max(1, timeout),
        "async": bool(handler.get("async", False)),
    }
    status_message = handler.get("statusMessage")
    if status_message is not None:
        normalized["statusMessage"] = status_message

    identity: dict[str, Any] = {
        "event_name": _STATE_EVENT_LABELS[event],
        "hooks": [normalized],
    }
    if event not in _MATCHER_FREE_EVENTS and matcher is not None:
        identity["matcher"] = matcher

    payload = json.dumps(
        _canonical_json_value(identity), separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _hashable_identity(entry: dict[str, Any], handler: dict[str, Any]) -> bool:
    """Whether :func:`_handler_trust_hash` can be computed for ``handler`` in
    ``entry``: its matcher and its status message are strings where present."""
    matcher = entry.get("matcher")
    status_message = handler.get("statusMessage")
    return (matcher is None or isinstance(matcher, str)) and (
        status_message is None or isinstance(status_message, str)
    )


_NO_TRUST_EVIDENCE: dict[str, Any] = {
    "registered": False,
    "approved": 0,
    "total": 0,
    "verdict": "unknown",
}


def _hooks_trust_scan(*, codex_home: Path | None = None) -> dict[str, Any]:
    """Walk our registered handlers once, returning the whole approval picture.

    Both public readers below are views on this one walk, so the verdict can
    never disagree with the counts it was drawn from.

    ``total`` is every OpenPhysics handler standing in a registration table,
    including one riding an event outside the state vocabulary, or one whose
    matcher or status message is not a string — registered, but not
    assessable for approval. ``approved`` counts only handlers whose
    recorded hash matches the definition now on disk: a stale hash is an
    approval Codex will re-prompt for, so it does not count as one.

    Read-only; tolerant of a missing/garbled config.
    """
    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    config = _read_config(codex_home)
    if config is None:
        return dict(_NO_TRUST_EVIDENCE)

    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return dict(_NO_TRUST_EVIDENCE)
    # Codex writes ``[hooks.state]`` only once something has been approved, so an
    # absent table means no approvals — not an absent registration. The walk runs
    # either way and every handler reads as approval-absent, which is what the
    # freshly-registered, not-yet-approved config genuinely is.
    state = hooks.get("state")
    if not isinstance(state, dict):
        state = {}

    # Per-handler outcomes, kept apart because they are different evidence:
    # a state entry whose hash MISMATCHES our handler is positive proof the
    # recorded approval predates the current definition (Codex will
    # re-prompt) — while an ABSENT entry cannot distinguish "never approved"
    # from "recorded under a path spelling we did not reproduce" (a
    # symlinked CODEX_HOME writes the resolved path into the key). Absence
    # escalates to untrusted only beside a matched sibling, where the
    # approval flow demonstrably ran against this config and skipped one of
    # ours. An event name outside the state vocabulary that carries our
    # marker degrades everything to unknown: a Codex rename must not read
    # as silently trusted.
    matched = mismatched = absent = unassessable = 0
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        if event not in _STATE_EVENT_LABELS:
            unassessable += sum(
                1
                for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
                for handler in entry["hooks"]
                if isinstance(handler, dict)
                and _OPENPHYSICS_HOOK_OWNER_PREFIX in str(handler.get("command") or "")
            )
            continue
        for entry_index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            handlers = entry.get("hooks")
            if not isinstance(handlers, list):
                continue
            for handler_index, handler in enumerate(handlers):
                if not isinstance(handler, dict):
                    continue
                command = handler.get("command")
                if not isinstance(command, str):
                    continue
                if _OPENPHYSICS_HOOK_OWNER_PREFIX not in command:
                    continue
                if not _hashable_identity(entry, handler):
                    # A matcher or status message of a kind Codex does not
                    # take (a TOML date, a table): no hash of ours can be
                    # compared with a record, so the handler is not assessable.
                    unassessable += 1
                    continue
                suffix = (
                    f":{_STATE_EVENT_LABELS[event]}:{entry_index}:{handler_index}"
                )
                recorded = state.get(f"{config_path}{suffix}")
                if not isinstance(recorded, dict):
                    recorded = next(
                        (
                            value
                            for key, value in state.items()
                            if key.endswith(suffix) and isinstance(value, dict)
                        ),
                        None,
                    )
                if not isinstance(recorded, dict):
                    absent += 1
                    continue
                expected = _handler_trust_hash(
                    event=event, matcher=entry.get("matcher"), handler=handler
                )
                if recorded.get("trusted_hash") == expected:
                    matched += 1
                else:
                    mismatched += 1

    if mismatched:
        verdict = "untrusted"
    elif unassessable:
        verdict = "unknown"
    elif absent:
        verdict = "untrusted" if matched else "unknown"
    elif not matched:
        verdict = "unknown"
    else:
        verdict = "trusted"

    total = matched + mismatched + absent + unassessable
    return {
        "registered": total > 0,
        "approved": matched,
        "total": total,
        "verdict": verdict,
    }


def hooks_trust_state(*, codex_home: Path | None = None) -> str:
    """Whether Codex has been given approval to run the OpenPhysics hooks.

    Registration and approval are separate gates: Codex reads a registered hook
    from ``~/.codex/config.toml`` but skips it at dispatch until the user
    approves it, and records that approval per handler in ``[hooks.state]`` as
    the hash of the handler's normalized identity. Comparing that recorded hash
    against the one our own registered handlers currently produce distinguishes
    "the user never approved these" from "approved, but not firing" — which
    registration evidence alone cannot.

    Returns:
    - ``"trusted"``   — every OpenPhysics handler carries a matching approval.
    - ``"untrusted"`` — at least one has none, or carries a hash for a
      definition we have since rewritten (Codex re-prompts in both cases).
    - ``"unknown"``   — no evidence: missing/garbled config, no ``[hooks.state]``
      table, or no OpenPhysics handler registered (the registration row owns
      that).

    Read-only; tolerant of a missing/garbled config.
    """
    return str(_hooks_trust_scan(codex_home=codex_home)["verdict"])


def hooks_trust_breakdown(*, codex_home: Path | None = None) -> dict[str, Any]:
    """The per-handler approval tally behind :func:`hooks_trust_state`.

    ``{"registered": bool, "approved": int, "total": int, "verdict": str}``.
    The verdict is a whole-config judgment; a surface that has to tell the user
    how much of the way there they are needs the counts underneath it —
    "3 of 6 approved" is the same untrusted verdict as "0 of 6", and they are
    different situations to be in.

    ``registered`` is ``total > 0``: our handlers are in the registration
    tables, whatever Codex has recorded about approving them.

    Read-only; tolerant of a missing/garbled config, which reports as
    unregistered with an unknown verdict.
    """
    return _hooks_trust_scan(codex_home=codex_home)
