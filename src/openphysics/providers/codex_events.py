"""Normalize completed paginated Codex items to the legacy observation shapes."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime


class MessageMirrors:
    """Pair matching representations without erasing repeated same-source text."""

    def __init__(self) -> None:
        self.seen: dict[tuple, list[tuple[str | None, set[str]]]] = {}

    def copy(self) -> MessageMirrors:
        result = MessageMirrors()
        result.seen = deepcopy(self.seen)
        return result

    def include(self, turn: str | None, role: str, text: str, phase: str | None,
                identity: str | None, source: str) -> bool:
        peers = self.seen.setdefault((turn, role, " ".join(text.split()), phase), [])
        for index, (peer_id, sources) in enumerate(peers):
            if identity is not None and identity == peer_id:
                sources.add(source)
                return False
            if source not in sources and (identity is None or peer_id is None):
                sources.add(source)
                peers[index] = (peer_id or identity, sources)
                return False
        peers.append((identity, {source}))
        return True


def normalize_record(record: dict) -> dict:
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return record
    if record.get("type") == "event_msg" and payload.get("type") == "agent_message":
        return {**record, "type": "response_item", "_codex_representation": "legacy", "payload": {
            "type": "message", "role": "assistant", "id": payload.get("id"),
            "content": [{"type": "output_text", "text": payload.get("message", "")}],
            "phase": payload.get("phase"), "turn_id": payload.get("turn_id"),
        }}
    if record.get("type") != "event_msg" or payload.get("type") != "item_completed":
        return record
    item = payload.get("item")
    if not isinstance(item, dict):
        return record
    item_type = item.get("type")
    if item_type == "McpToolCall":
        result = item.get("result")
        error = item.get("error")
        normalized = {
            "type": "mcp_tool_call_end",
            "call_id": item.get("id"),
            "turn_id": payload.get("turn_id"),
            "invocation": {key: item.get(key) for key in ("server", "tool", "arguments")},
            "result": {"Ok": result} if isinstance(result, dict) else {"Err": error},
            "failed": item.get("status") != "completed" or error is not None,
            "duration": item.get("duration"),
        }
    elif item_type in {"AgentMessage", "UserMessage"}:
        normalized = {
            "type": "message",
            "id": item.get("id"),
            "role": "assistant" if item_type == "AgentMessage" else "user",
            "content": item.get("content", []),
            "phase": item.get("phase"),
            "turn_id": payload.get("turn_id"),
        }
    else:
        return record
    result = dict(record)
    result["_codex_representation"] = "completed"
    result["payload"] = normalized
    if item_type != "McpToolCall":
        result["type"] = "response_item"
    completed = payload.get("completed_at_ms")
    if type(completed) is int and completed > 0:
        try:
            result["timestamp"] = datetime.fromtimestamp(completed / 1000, UTC).isoformat()
        except (ValueError, OverflowError, OSError):
            pass
    return result
