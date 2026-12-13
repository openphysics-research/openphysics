"""Decoder for React Router "turbo-stream" SSR hydration payloads.

ChatGPT share pages embed the shared conversation in the page's server-render
stream: one or more ``window.__reactRouterContext.streamController.enqueue("…")``
script calls, each carrying a JSON-encoded chunk. A chunk is a flat *heap* — a
JSON array in which index 0 is the root value, objects are encoded as
``{"_<keyIndex>": <valueIndex>, …}``, array elements are heap indices, and
negative indices are sentinel codes (undefined/NaN/…, all decoded here as
``None``). Later chunks resolve deferred promises and are prefixed
``P<id>:``.

The decoder is deliberately lenient — unknown shapes pass through undecoded
rather than failing the import — because the page format is OpenAI's to change.
:func:`extract_conversation` is the entry point: it scans every chunk for the
best candidate conversation payload (a mapping of nodes plus title /
current-node metadata, the same shape the retired ``backend-api/share``
endpoint served).
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

from .links import ShareFetchError

_ENQUEUE_MARKER = "streamController.enqueue("
_PROMISE_PREFIX = re.compile(r"^P\d+:")
_SCRIPT_TAG = re.compile(
    r"<script\b[^>]*>(?P<body>.*?)</script>", re.IGNORECASE | re.DOTALL
)


class TurboStreamError(ShareFetchError):
    """The page did not yield a decodable turbo-stream conversation."""


def iter_stream_chunks(html: str) -> Iterator[str]:
    """Yield each enqueue call's decoded chunk text, in page order."""
    pos = 0
    while True:
        start = html.find(_ENQUEUE_MARKER, pos)
        if start == -1:
            return
        literal_start = start + len(_ENQUEUE_MARKER)
        if literal_start >= len(html) or html[literal_start] != '"':
            pos = literal_start
            continue
        end = _scan_string_literal(html, literal_start)
        if end == -1:
            return
        literal = html[literal_start : end + 1]
        pos = end + 1
        try:
            chunk = json.loads(literal)
        except json.JSONDecodeError:
            continue
        if isinstance(chunk, str):
            yield chunk


def _scan_string_literal(text: str, open_quote: int) -> int:
    """Index of the closing unescaped double quote, or -1."""
    i = open_quote + 1
    while True:
        i = text.find('"', i)
        if i == -1:
            return -1
        backslashes = 0
        j = i - 1
        while j > open_quote and text[j] == "\\":
            backslashes += 1
            j -= 1
        if backslashes % 2 == 0:
            return i
        i += 1


def decode_chunk(chunk: str) -> Any:
    """Decode one chunk's heap and return its resolved root value."""
    body = _PROMISE_PREFIX.sub("", chunk.strip())
    try:
        heap = json.loads(body)
    except json.JSONDecodeError as exc:
        raise TurboStreamError(f"turbo-stream chunk is not JSON: {exc}") from exc
    if not isinstance(heap, list) or not heap:
        raise TurboStreamError("turbo-stream chunk is not a non-empty heap array")
    return _resolve(heap, 0, {})


def _resolve(heap: list[Any], index: int, memo: dict[int, Any]) -> Any:
    if index < 0 or index >= len(heap):
        return None
    if index in memo:
        return memo[index]
    value = heap[index]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        memo[index] = out
        for raw_key, raw_val in value.items():
            if raw_key.startswith("_") and raw_key[1:].lstrip("-").isdigit():
                key = _resolve(heap, int(raw_key[1:]), memo)
            else:
                key = raw_key
            if not isinstance(key, str):
                key = str(key)
            out[key] = (
                _resolve(heap, raw_val, memo) if isinstance(raw_val, int) else raw_val
            )
        return out
    if isinstance(value, list):
        out_list: list[Any] = []
        memo[index] = out_list
        out_list.extend(
            _resolve(heap, element, memo) if isinstance(element, int) else element
            for element in value
        )
        return out_list
    return value


def _iter_candidate_payloads(value: Any) -> Iterator[dict[str, Any]]:
    """Walk a resolved tree for dicts that look like a conversation payload."""
    stack: list[Any] = [value]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            if isinstance(current.get("mapping"), dict) and current["mapping"]:
                yield current
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _score(payload: dict[str, Any]) -> tuple[int, int, int]:
    mapping = payload.get("mapping")
    mapping_size = len(mapping) if isinstance(mapping, dict) else 0
    current_node = payload.get("current_node")
    current_valid = int(
        isinstance(current_node, str)
        and isinstance(mapping, dict)
        and current_node in mapping
    )
    has_title = int(isinstance(payload.get("title"), str))
    return (current_valid, has_title, mapping_size)


def extract_conversation(html: str) -> dict[str, Any]:
    """Extract the shared-conversation payload from a share page's HTML.

    Scans the turbo-stream chunks first; falls back to plain JSON blobs in
    ``<script>`` tags (the pre-React-Router page format) so a format
    reversion keeps working. Raises :class:`TurboStreamError` when no
    candidate carries a message ``mapping``.
    """
    candidates: list[dict[str, Any]] = []
    for chunk in iter_stream_chunks(html):
        try:
            root = decode_chunk(chunk)
        except TurboStreamError:
            continue
        candidates.extend(_iter_candidate_payloads(root))

    if not candidates:
        for match in _SCRIPT_TAG.finditer(html):
            body = match.group("body").strip()
            if not body or body[0] not in "{[":
                continue
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                continue
            candidates.extend(_iter_candidate_payloads(parsed))

    if not candidates:
        raise TurboStreamError(
            "share page did not contain an embedded conversation payload"
        )
    return max(candidates, key=_score)
