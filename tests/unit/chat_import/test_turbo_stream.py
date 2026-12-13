"""Unit tests for the turbo-stream decoder against the real share-page fixture."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.chat_import.turbo_stream import (
    TurboStreamError,
    decode_chunk,
    extract_conversation,
    iter_stream_chunks,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "chat_import"


@pytest.fixture(scope="module")
def share_page_html() -> str:
    return (FIXTURES / "chatgpt_share_page.html").read_text(encoding="utf-8")


def test_iter_stream_chunks_finds_both_enqueues(share_page_html: str) -> None:
    chunks = list(iter_stream_chunks(share_page_html))
    assert len(chunks) == 2
    assert chunks[0].lstrip().startswith("[")
    assert chunks[1].startswith("P")


def test_decode_chunk_resolves_object_and_array_references() -> None:
    heap = [
        {"_1": 2, "_3": 4},
        "title",
        "hello",
        "items",
        [5, 6],
        "a",
        "b",
    ]
    chunk = json.dumps(heap)
    assert decode_chunk(chunk) == {"title": "hello", "items": ["a", "b"]}


def test_decode_chunk_maps_negative_sentinels_to_none() -> None:
    heap = [{"_1": -5, "_2": -6}, "gone", "also_gone"]
    assert decode_chunk(json.dumps(heap)) == {"gone": None, "also_gone": None}


def test_decode_chunk_strips_promise_prefix() -> None:
    assert decode_chunk('P9339:[{"_1":2},"ok",true]\n') == {"ok": True}


def test_decode_chunk_rejects_non_heap_payloads() -> None:
    with pytest.raises(TurboStreamError):
        decode_chunk("not json at all")
    with pytest.raises(TurboStreamError):
        decode_chunk('{"an":"object"}')


def test_decode_chunk_tolerates_reference_cycles() -> None:
    heap = [{"_1": 0}, "self"]
    resolved = decode_chunk(json.dumps(heap))
    assert resolved["self"] is resolved


def test_extract_conversation_from_real_share_page(share_page_html: str) -> None:
    payload = extract_conversation(share_page_html)
    assert payload["title"] == "Smoke test capabilities"
    mapping = payload["mapping"]
    assert isinstance(mapping, dict) and len(mapping) > 10
    assert payload["current_node"] in mapping
    roles = {
        node["message"]["author"]["role"]
        for node in mapping.values()
        if isinstance(node, dict) and isinstance(node.get("message"), dict)
    }
    assert {"user", "assistant"} <= roles


def test_extract_conversation_falls_back_to_plain_script_json() -> None:
    payload = {
        "title": "Legacy page",
        "current_node": "n1",
        "mapping": {"n1": {"parent": None, "children": []}},
    }
    html = f"<html><script>{json.dumps({'data': payload})}</script></html>"
    assert extract_conversation(html)["title"] == "Legacy page"


def test_extract_conversation_raises_when_nothing_embedded() -> None:
    with pytest.raises(TurboStreamError):
        extract_conversation("<html><body>client-side app</body></html>")
