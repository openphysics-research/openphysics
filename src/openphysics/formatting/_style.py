"""Shared style primitives for the agent-facing formatting corpus.

House style for every formatter in this package:

- Do NOT echo back content the caller just supplied — node content, notes,
  scripts, expressions, the wolframscript command. Agents already hold their
  inputs in context, so re-sending them is pure context duplication. Surface
  only the durable outcome: label/status, the counts and warnings that carry
  signal, and what else changed as a result. A *digest* of what landed — a
  description head, a body's length — is the durable record's shape rather than
  the body, and is what lets an author verify a write without reading it back.
- Keep output compact. Prefer one labelled line over a JSON blob; emphasise
  the few fields that matter.
- Strip compute results of input echo, backend identifier, sandbox state, and
  other internal plumbing. The agent gets the produced output, success state,
  warnings, error, and timing only.

These helpers are package-internal: namespace modules import them; nothing
outside ``formatting/`` should.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Mapping, Sequence

from ..common import NodeRecord


#: How many `changed since` entries a lapsed verdict's line names before it
#: elides the rest: the Critic's worklist row and the author's three lapse lines.
#: A code directory can move dozens of files in a round, and the line has to
#: stay one line its reader reads at a glance.
CHANGED_SINCE_LIMIT = 8


_IDENTIFIER_ESCAPED = {"Cc", "Zl", "Zp"}


def one_line_identifier(value: Any) -> str:
    """Render a one-line identifier, using a reversible JSON string when quoted."""
    identifier = str(value)
    if not identifier.startswith('"') and not any(
        unicodedata.category(char) in _IDENTIFIER_ESCAPED for char in identifier
    ):
        return identifier
    return "".join(
        f"\\u{ord(char):04x}" if unicodedata.category(char) in _IDENTIFIER_ESCAPED else char
        for char in json.dumps(identifier, ensure_ascii=False)
    )


def changed_since_list(changed: Sequence[Any]) -> str:
    """The ``changed since`` list of a lapsed verdict, as its line names it.

    The first :data:`CHANGED_SINCE_LIMIT` entries, comma-separated, then
    ``(+N more)`` for the rest; empty for an empty list. The Critic's worklist
    row and the author's three lapse lines both render it through here, so the
    two name one list in one shape.
    """
    # A changed path occupies one physical line.
    entries = [one_line_identifier(item) for item in changed]
    head = ", ".join(entries[:CHANGED_SINCE_LIMIT])
    remainder = len(entries) - CHANGED_SINCE_LIMIT
    return f"{head} (+{remainder} more)" if remainder > 0 else head


def repair_deleted_dependencies_line(labels: Sequence[str]) -> str:
    return f"Repair deletion removed {', '.join(map(one_line_identifier, labels))} from this draft's dependencies."


def flag_suffix(flagged: bool, reason: str | None = None) -> str:
    """The ``[FLAGGED: …]`` marker a row carries when the node is flagged.

    The reason is agent-authored and rides the end of a listing row, so it
    goes through :func:`one_line` like every other single-line field — a
    newline in it would otherwise close the marker on one line and leave the
    rest reading as further rows.
    """
    if not flagged:
        return ""
    if reason:
        return f" [FLAGGED: {one_line(reason)}]"
    return " [FLAGGED]"


def inherited_flag_suffix(label: str | None) -> str:
    return f" [INHERITED FLAG FROM {one_line(label)}]" if label else ""


def build_policy_marker(item: Mapping[str, Any]) -> str:
    """Deviation-only build-policy marker for papers / onboarded material."""
    return " [do not build upon]" if item.get("build_policy") == "do_not_build" else ""


def node_summary_line(
    label: str,
    status: str,
    description: str,
    *,
    flagged: bool = False,
    reason: str | None = None,
    inherited_from: str | None = None,
) -> str:
    """Bulleted ``- LABEL [status] description`` line for read/listing output.

    The description is spliced through :func:`one_line`: the row is one line,
    and an embedded newline would otherwise read as further rows of the listing.
    """
    return (
        f"- {label} [{status}] {one_line(description)}"
        f"{flag_suffix(flagged, reason)}{inherited_flag_suffix(inherited_from)}"
    )


def one_line(value: Any) -> str:
    """``value`` as a single line: every run of whitespace becomes one space.

    Agent-authored free text — a prenode description, a critic's feedback, a
    report summary — is spliced into renders whose structure is carried by line
    starts and indentation. A newline inside such a field would let the field's
    own text read as further rows of the block it sits in. Collapsing the
    whitespace keeps a single-line field single-line, so the render's shape
    stays the formatter's to state.

    Single-line fields only. A body deliberately rendered across lines (a
    ``suggested_diff``, a node's ``content``) keeps its own treatment.
    """
    return " ".join(str(value if value is not None else "").split())


def head_with_remainder(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit``, the cut's size marked.

    The house elision shape — ``store.changelog._bounded_body`` and the
    subscription delta render write the same marker. A bare ellipsis says a cut
    happened; the remainder says how much is behind the retrieval call, which is
    what a reader decides on.

    Composes on :func:`one_line`: every caller renders one field on one line,
    and the cut is measured against the collapsed text the reader is served.
    """
    text = one_line(text)
    if len(text) <= limit:
        return text
    head = text[:limit].rstrip()
    return f"{head}… (+{len(text) - len(head)} chars)"


def warnings_block(warnings: Sequence[str]) -> str:
    if not warnings:
        return ""
    return "\nWarnings:\n  - " + "\n  - ".join(warnings)


def _error_message(error: Any) -> str:
    """Normalize one error item to a line.

    Tolerates the three shapes envelope formatters receive: a bare string
    (target validation), ``{"message": ...}`` (cluster ``_typed`` rejection),
    and ``{"field": ..., "message": ...}`` (wizard / init validation)."""
    if isinstance(error, Mapping):
        message = error.get("message", "")
        field = error.get("field")
        return f"{field}: {message}" if field else str(message)
    return str(error)


def error_block(header: str, errors: Sequence[Any] | None) -> str:
    """Distinct labelled failure block for ``{ok: false, errors: [...]}`` envelopes.

    Renders ``<header>:`` followed by one bulleted line per error. The success
    layout must not be reached on this branch."""
    items = list(errors or [])
    if not items:
        return f"{header}: (no detail provided)"
    return f"{header}:\n  - " + "\n  - ".join(_error_message(item) for item in items)


def node_summary(node: NodeRecord) -> str:
    """Compact ``LABEL [status]`` summary for write confirmations.

    Deliberately drops dependency/tag/variable counts: the agent already
    supplied those values in the call, so re-emitting any aggregate is pure
    context cost. The flag suffix is the only modifier kept because flagging
    is a state the write may have triggered or interacted with."""
    return (
        f"{node.label} [{node.status}]"
        f"{flag_suffix(node.flagged and node.flag_source != 'inherited', node.flag_reason)}"
        f"{inherited_flag_suffix(node.flag_inherited_from)}"
    )


def verb_for_operation(operation: str, *, default: str = "Stored") -> str:
    if operation == "update":
        return "Updated"
    if operation == "noop":
        return "Unchanged"
    return default


def compact_compute_result(result: Mapping[str, Any] | Any) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        try:
            result = result.to_agent_dict()  # type: ignore[union-attr]
        except AttributeError:
            return {"output": str(result), "success": True}
    payload: dict[str, Any] = {
        "output": result.get("output"),
        "output_form": result.get("output_form"),
        "success": result.get("success"),
        "warnings": list(result.get("warnings") or []),
        "duration_ms": result.get("duration_ms"),
        "notes": list(result.get("notes") or []),
        "kernel": result.get("kernel"),
        "kernel_route": result.get("kernel_route"),
    }
    if result.get("error"):
        payload["error"] = result["error"]
    return payload


#: A kernel message names itself before its text: ``Solve::ifun: …``, or a
#: context-qualified ``Experimental`CreateNumericalFunction::optrs: …``. The
#: ``::tag`` half is the part that identifies the diagnostic across contexts.
_MESSAGE_NAME_RE = re.compile(r"(::[A-Za-z0-9]+)")

#: How many message names the warning-class headline spells out before it
#: counts the rest.
_HEADLINE_MESSAGE_NAMES = 2


def _message_identifier(warning: str) -> str:
    """The shortest text that identifies one kernel message.

    Its ``::tag`` where the message carries one, else the label it prints
    before its first colon, else a bounded head of the line itself.
    """
    text = str(warning).strip().splitlines()[0] if str(warning).strip() else ""
    match = _MESSAGE_NAME_RE.search(text)
    if match is not None:
        return match.group(1)
    label, separator, _ = text.partition(":")
    if separator and label.strip():
        return label.strip()
    return head_with_remainder(text, 40)


def _kernel_message_headline(warnings: Sequence[str]) -> str:
    """The warning-class headline a successful run carrying kernel messages
    leads with.

    A kernel that emitted diagnostics may have returned an unevaluated or
    degraded form while still exiting cleanly, so the bare success header
    would overstate the verdict. No demote-list is maintained: any message
    raises the headline, and the agent decides after reading them.
    """
    names = [_message_identifier(warning) for warning in warnings]
    shown = names[:_HEADLINE_MESSAGE_NAMES]
    remainder = len(names) - len(shown)
    listed = ", ".join(shown)
    if remainder > 0:
        listed = f"{listed} (+{remainder} more)"
    return (
        "Completed with kernel messages — the result may be unevaluated or "
        f"degraded; inspect before use: {listed}."
    )


def compute_text(payload: dict[str, Any]) -> str:
    output_form = payload.get("output_form") or "plain"
    success = payload.get("success", True)
    duration_ms = payload.get("duration_ms")
    warnings = payload.get("warnings") or []
    lines: list[str] = []
    # A failure has no output to interpret, so the form is dropped from its
    # header (it may also be the very value the call was rejected over).
    if success and warnings:
        lines.append(_kernel_message_headline(warnings))
        lines.append(f"Output ({output_form}):")
    else:
        lines.append(f"Output ({output_form}):" if success else "Compute failed:")
    output = payload.get("output")
    if output:
        lines.append(str(output))
    elif success:
        # A suppressed assignment (most CAS setup lines) legitimately produces
        # nothing; without the marker an empty body reads as a swallowed
        # result and provokes a redundant re-run.
        lines.append("(no output — the call succeeded)")
    if payload.get("error"):
        message = str(payload["error"])
        # One error shape across backends: strip a backend's own
        # "Error,"/"Error:" opener, then apply the corpus prefix.
        stripped = re.sub(r"^error[,:]\s*", "", message, flags=re.IGNORECASE)
        lines.append(f"Error: {stripped}")
    if warnings:
        lines.append("Warnings:")
        for warning in warnings:
            lines.append(f"  - {warning}")
    for note in payload.get("notes") or []:
        lines.append(str(note))
    kernel_line = _kernel_line(payload)
    if kernel_line:
        lines.append(kernel_line)
    if duration_ms is not None:
        lines.append(f"Duration: {duration_ms} ms.")
    return "\n".join(lines)


def _kernel_line(payload: Mapping[str, Any]) -> str:
    """``Kernel: <product> <version> (<route>).`` — which kernel ran the call.

    Two runs of byte-identical input can be served by different installs, so
    the identity is the difference a divergence report turns on. Omitted
    entirely on a call that never reached a kernel.
    """
    kernel = payload.get("kernel")
    route = payload.get("kernel_route")
    if not kernel:
        return ""
    return f"Kernel: {kernel} ({route})." if route else f"Kernel: {kernel}."
