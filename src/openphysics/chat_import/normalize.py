"""Provider payload → cleaned conversation document.

The cleaned copy is the review artifact for the wizard's chat share-link
import: the visible user/assistant turns of the conversation's current
branch. Deep-research reports are inlined where ChatGPT buries them in tool
metadata; thinking and tool traffic are dropped (and counted, so the rendered
header can point the reader at ``raw.json`` for them); attachments reduce to
named placeholders.

Every function here is a pure transform of the fetched payload — no network,
no disk.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .links import ShareFetchError

# Assistant content types that are reasoning/plumbing, not answer text.
_CHATGPT_TRACE_CONTENT_TYPES = frozenset(
    {"thoughts", "reasoning_recap", "model_editable_context", "execution_output"}
)
_CHATGPT_VISIBLE_ROLES = frozenset({"user", "assistant"})
# ChatGPT embeds citation/widget references as Unicode private-use-area spans:
# U+E200 <kind> U+E202 <reference> U+E201 (cite/forecast/finance widget hooks).
# The references point at UI widgets that do not exist outside chatgpt.com, so
# the whole span is dropped, plus any stray PUA characters.
_PUA_SPAN_RE = re.compile("\ue200[^\ue201]*\ue201")
_PUA_CHAR_RE = re.compile("[\ue000-\uf8ff]")


def _strip_chatgpt_markers(text: str) -> str:
    cleaned = _PUA_SPAN_RE.sub("", text)
    cleaned = _PUA_CHAR_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned)


@dataclass(slots=True)
class Turn:
    role: str  # "user" | "assistant"
    text: str


@dataclass(slots=True)
class ChatDocument:
    """The cleaned conversation, ready for the Markdown renderer."""

    source: str
    share_url: str
    title: str
    turns: list[Turn] = field(default_factory=list)
    model: str | None = None
    created_at: str | None = None
    omitted_count: int = 0


def normalize_conversation(
    *, source: str, share_url: str, title: str, payload: dict[str, Any]
) -> ChatDocument:
    """Dispatch to the per-source normalizer."""
    if source == "chatgpt":
        return _normalize_chatgpt(share_url=share_url, title=title, payload=payload)
    if source == "claude":
        return _normalize_claude(share_url=share_url, title=title, payload=payload)
    raise ShareFetchError(f"No normalizer for source {source!r}.")


def _append_turn(document: ChatDocument, role: str, text: str) -> None:
    """Append a turn, merging into the previous one when the role repeats.

    Both sources emit multi-message turns (ChatGPT splits long answers across
    nodes; a deep-research report lands beside its status stub); merging keeps
    the cleaned copy one heading per speaker turn.
    """
    cleaned = text.strip()
    if not cleaned:
        return
    if document.turns and document.turns[-1].role == role:
        document.turns[-1].text += f"\n\n{cleaned}"
    else:
        document.turns.append(Turn(role=role, text=cleaned))


# ---- ChatGPT ---------------------------------------------------------------


def _normalize_chatgpt(
    *, share_url: str, title: str, payload: dict[str, Any]
) -> ChatDocument:
    mapping = payload.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise ShareFetchError("ChatGPT payload has no conversation mapping.")

    document = ChatDocument(source="chatgpt", share_url=share_url, title=title)
    model = payload.get("default_model_slug")
    document.model = model if isinstance(model, str) and model.strip() else None
    created = payload.get("create_time")
    if isinstance(created, (int, float)) and created > 0:
        from datetime import UTC, datetime

        document.created_at = (
            datetime.fromtimestamp(float(created), tz=UTC)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )

    for node_id in _linearize(mapping, _start_node_id(payload, mapping)):
        node = mapping.get(node_id)
        message = node.get("message") if isinstance(node, dict) else None
        if not isinstance(message, dict):
            continue

        report_text = _deep_research_report_text(message)
        if report_text:
            _append_turn(document, "assistant", report_text)

        role = _as_dict(message.get("author")).get("role")
        content = _as_dict(message.get("content"))
        content_type = content.get("content_type")
        recipient = message.get("recipient", "all")
        hidden = bool(
            _as_dict(message.get("metadata")).get(
                "is_visually_hidden_from_conversation"
            )
        )
        if hidden:
            continue
        is_trace = (
            role not in _CHATGPT_VISIBLE_ROLES
            or recipient != "all"
            or content_type in _CHATGPT_TRACE_CONTENT_TYPES
            or (role == "assistant" and content_type == "code")
        )
        if is_trace:
            if not report_text:
                document.omitted_count += 1
            continue

        text = _chatgpt_content_text(content)
        attachment_names = _chatgpt_attachment_names(message)
        if attachment_names:
            listed = ", ".join(attachment_names)
            text = f"{text}\n\n*[Attached: {listed}]*" if text.strip() else f"*[Attached: {listed}]*"
        _append_turn(document, str(role), text)

    return document


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _start_node_id(payload: dict[str, Any], mapping: dict[str, Any]) -> str:
    current_node = payload.get("current_node")
    if isinstance(current_node, str) and current_node in mapping:
        return current_node
    # Newest eligible leaf, preferring visible conversation turns — the same
    # heuristic ChatGPT's UI applies when current_node is stale.
    best: tuple[int, float, str] | None = None
    for node_id, node in mapping.items():
        node_obj = _as_dict(node)
        children = node_obj.get("children")
        if isinstance(children, list) and children:
            continue
        message = _as_dict(node_obj.get("message"))
        role = _as_dict(message.get("author")).get("role")
        eligible = int(
            role in _CHATGPT_VISIBLE_ROLES
            and message.get("recipient", "all") == "all"
            and not _as_dict(message.get("metadata")).get(
                "is_visually_hidden_from_conversation"
            )
        )
        create_time = message.get("create_time")
        stamp = float(create_time) if isinstance(create_time, (int, float)) else 0.0
        key = (eligible, stamp, node_id)
        if best is None or key > best:
            best = key
    if best is None:
        raise ShareFetchError("ChatGPT conversation mapping has no leaf nodes.")
    return best[2]


def _linearize(mapping: dict[str, Any], start_node_id: str) -> list[str]:
    """Root→leaf node chain for the selected branch (parent walk, reversed)."""
    chain: list[str] = []
    visited: set[str] = set()
    current: str | None = start_node_id
    while isinstance(current, str) and current in mapping:
        if current in visited:
            raise ShareFetchError(
                f"cycle in ChatGPT conversation mapping at node {current}"
            )
        visited.add(current)
        chain.append(current)
        current = _as_dict(mapping.get(current)).get("parent")
    chain.reverse()
    return chain


def _chatgpt_content_text(content: dict[str, Any]) -> str:
    parts = content.get("parts")
    if isinstance(parts, list):
        rendered: list[str] = []
        for part in parts:
            if isinstance(part, str):
                rendered.append(part)
            elif isinstance(part, dict):
                text_value = part.get("text")
                if isinstance(text_value, str):
                    rendered.append(text_value)
                else:
                    kind = part.get("content_type")
                    label = {
                        "image_asset_pointer": "image",
                        "audio_asset_pointer": "audio",
                        "video_container_asset_pointer": "video",
                    }.get(kind, kind if isinstance(kind, str) else "attachment")
                    rendered.append(f"*[{label}]*")
        return _strip_chatgpt_markers("\n".join(chunk for chunk in rendered if chunk))
    if isinstance(parts, str):
        return _strip_chatgpt_markers(parts)
    text_value = content.get("text")
    if isinstance(text_value, str):
        return _strip_chatgpt_markers(text_value)
    return ""


def _chatgpt_attachment_names(message: dict[str, Any]) -> list[str]:
    attachments = _as_dict(message.get("metadata")).get("attachments")
    if not isinstance(attachments, list):
        return []
    names: list[str] = []
    for item in attachments:
        if isinstance(item, dict):
            name = item.get("name") or item.get("filename")
            names.append(str(name) if name else "(unnamed file)")
    return names


def _deep_research_report_text(message: dict[str, Any]) -> str:
    """The completed deep-research report a tool message carries, if any.

    ChatGPT stores the report in ``metadata.chatgpt_sdk.widget_state`` (as a
    dict or a JSON string); the visible message is only a status stub, so the
    report is surfaced as assistant text with its source list appended.
    """
    widget_state = _as_dict(message.get("metadata")).get("chatgpt_sdk")
    widget_state = _as_dict(widget_state).get("widget_state")
    if isinstance(widget_state, str):
        try:
            widget_state = json.loads(widget_state)
        except json.JSONDecodeError:
            return ""
    widget_state = _as_dict(widget_state)
    report_message = _as_dict(widget_state.get("report_message"))
    if not report_message:
        return ""
    report_text = _chatgpt_content_text(_as_dict(report_message.get("content"))).strip()
    if not report_text:
        return ""

    sources: list[str] = []
    seen: set[str] = set()
    metadata = _as_dict(report_message.get("metadata"))
    for reference in metadata.get("content_references") or []:
        for item in _as_dict(reference).get("items") or []:
            item_obj = _as_dict(item)
            url = item_obj.get("url")
            if isinstance(url, str) and url.strip() and url not in seen:
                seen.add(url)
                report_title = item_obj.get("title")
                label = (
                    report_title.strip()
                    if isinstance(report_title, str) and report_title.strip()
                    else url
                )
                sources.append(f"- [{label}]({url})")
    if sources:
        report_text += "\n\n**Report sources**\n\n" + "\n".join(sources)
    return f"**Deep-research report**\n\n{report_text}"


# ---- Claude ----------------------------------------------------------------


def _normalize_claude(
    *, share_url: str, title: str, payload: dict[str, Any]
) -> ChatDocument:
    messages = payload.get("chat_messages")
    if not isinstance(messages, list):
        raise ShareFetchError("Claude payload has no chat_messages list.")

    document = ChatDocument(source="claude", share_url=share_url, title=title)
    created = payload.get("created_at")
    if isinstance(created, str) and created.strip():
        document.created_at = created

    ordered = sorted(
        (m for m in messages if isinstance(m, dict)),
        key=lambda m: m.get("index", 0) if isinstance(m.get("index"), int) else 0,
    )
    for message in ordered:
        sender = message.get("sender")
        role = {"human": "user", "assistant": "assistant"}.get(str(sender))
        if role is None:
            document.omitted_count += 1
            continue

        text = message.get("text")
        if not (isinstance(text, str) and text.strip()):
            pieces: list[str] = []
            for block in message.get("content") or []:
                block_obj = _as_dict(block)
                if block_obj.get("type") == "text" and isinstance(
                    block_obj.get("text"), str
                ):
                    pieces.append(block_obj["text"])
                elif block_obj.get("type") in {"tool_use", "tool_result", "thinking"}:
                    document.omitted_count += 1
            text = "\n\n".join(pieces)

        names = _claude_attachment_names(message)
        if names:
            listed = ", ".join(names)
            text = f"{text}\n\n*[Attached: {listed}]*" if text.strip() else f"*[Attached: {listed}]*"
        _append_turn(document, role, text)

    return document


def _claude_attachment_names(message: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("attachments", "files"):
        for item in message.get(key) or []:
            if isinstance(item, dict):
                name = item.get("file_name") or item.get("name")
                names.append(str(name) if name else "(unnamed file)")
    return names
