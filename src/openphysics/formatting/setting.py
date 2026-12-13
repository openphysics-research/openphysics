"""Agent-facing formatters for the ``setting.*`` config read/write tools.

``get_config`` renders one ``path: value`` line per requested knob (or the whole
tree when unfiltered); ``set_config`` renders the per-path outcome, which is the
load-bearing part — a batch can apply some paths, stage others, and reject the
rest, so a single verdict line would be wrong. See ``_style`` for the house style.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ._style import build_policy_marker, error_block


def _render_value(value: Any) -> str:
    """A config value on one line: scalars bare, collections as compact JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return json.dumps(value)
    return json.dumps(value, sort_keys=True)


def _flatten(prefix: str, value: Any) -> list[tuple[str, Any]]:
    """Depth-first ``(dotted_path, leaf)`` pairs, so a whole-tree read renders
    as addressable paths the agent can pass straight back to ``set_config``."""
    if isinstance(value, Mapping) and value:
        rows: list[tuple[str, Any]] = []
        for key, sub in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            rows.extend(_flatten(child, sub))
        return rows
    return [(prefix, value)]


def format_setting_get_config(result: Mapping[str, Any]) -> str:
    """``setting.get_config`` — ``{config, unknown?}``."""
    config = result.get("config") or {}
    rows = _flatten("", config)
    lines = [f"Project settings ({len(rows)})"]
    lines.extend(f"- {path}: {_render_value(value)}" for path, value in rows)
    unknown = result.get("unknown") or []
    if unknown:
        lines.append("Unknown paths (no such setting): " + ", ".join(unknown))
    return "\n".join(lines)


def format_setting_set_config(result: Mapping[str, Any]) -> str:
    """``setting.set_config`` — the per-path outcome of a batch write.

    Groups by outcome so the agent reads what landed, what awaits the user, and
    what it must not retry as-is. Staged paths carry the pending caveat because
    reporting them as done is the mistake this tool's contract exists to prevent.

    A per-path ``rejected`` outcome is one line of that grouping. A guard that
    refuses the whole batch arrives instead as
    ``{ok: false, errors: [{message}]}`` — no path was decided, so there is no
    grouping to render.
    """
    if not result.get("ok", True):
        return error_block("setting.set_config rejected", result.get("errors"))
    outcomes = result.get("outcomes") or []
    applied = [o for o in outcomes if o.get("status") == "applied"]
    staged = [o for o in outcomes if o.get("status") == "staged"]
    rejected = [o for o in outcomes if o.get("status") == "rejected"]
    lines: list[str] = []
    if applied:
        lines.append("Applied: " + ", ".join(str(o.get("path")) for o in applied))
    if staged:
        lines.append(
            "Staged for the user's approval (NOT yet in effect — report as pending): "
            + ", ".join(str(o.get("path")) for o in staged)
        )
    if rejected:
        lines.append("Rejected:")
        lines.extend(
            f"- {o.get('path')}: {o.get('message') or 'rejected'}" for o in rejected
        )
    if not lines:
        return "No settings written."
    return "\n".join(lines)


def format_setting_get_wizard_state(result: Mapping[str, Any]) -> str:
    """``setting.get_wizard_state`` — the one-call bootstrap read.

    Renders the onboarded material regardless of ``wizard_active``: the wizard
    guide's onboarded-material step runs after Finish Setup too.
    """
    lines = [
        f"Wizard: {'active' if result.get('wizard_active', True) else 'finished'}"
    ]
    question = (result.get("research_question") or "").strip()
    lines.append(f"Research question: {question or '(unset)'}")
    conventions = result.get("conventions") or []
    if conventions:
        lines.append("Conventions:")
        lines.extend(f"  - {entry}" for entry in conventions)
    else:
        lines.append("Conventions: (none)")
    capabilities = result.get("capabilities") or {}
    if capabilities:
        lines.append("Capabilities:")
        for cap_id, record in capabilities.items():
            enabled = "enabled" if record.get("enabled") else "disabled"
            host = (
                "available"
                if record.get("available")
                else "unavailable on this host"
            )
            lines.append(f"  - {cap_id}: {enabled}, {host}")
    files = result.get("onboarded_files") or []
    if files:
        lines.append("Onboarded files (each carries a seeded target):")
        lines.extend(
            f"  - {item.get('path')}{build_policy_marker(item)}" for item in files
        )
    transcripts = result.get("onboarded_transcripts") or []
    if transcripts:
        lines.append("Imported transcripts (each carries a seeded target):")
        for item in transcripts:
            title = item.get("title") or item.get("share_url") or "(untitled)"
            lines.append(f"  - {title} [{item.get('status')}]")
    targets = result.get("targets") or []
    if targets:
        lines.append(
            "Targets: "
            + ", ".join(f"{t.get('label')} [{t.get('state')}]" for t in targets)
        )
    entries = result.get("guidance_entries") or []
    if entries:
        enabled_count = sum(1 for entry in entries if entry.get("enabled"))
        lines.append(f"Guidance entries: {len(entries)} ({enabled_count} enabled)")
    return "\n".join(lines)
