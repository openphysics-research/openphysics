"""Offline tests for the share-fetch transport orchestration.

``curl_cffi.requests.get`` is monkeypatched to serve the committed fixtures
(and synthetic error responses), so the fetch layer — the ChatGPT
page→backend-api fallback chain, the Claude endpoint, the anti-bot
interstitial guard, and the size cap — is exercised without network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.chat_import import ShareFetchError, UnsupportedSourceError, fetch_share
from openphysics.chat_import.fetch import MAX_PAYLOAD_BYTES
from openphysics.chat_import.links import ShareLink, parse_share_link

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "chat_import"
CHATGPT_URL = "https://chatgpt.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CLAUDE_URL = "https://claude.ai/share/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

CLOUDFLARE_HTML = "<!DOCTYPE html><html><head><title>Just a moment...</title></head></html>"


class _FakeResponse:
    def __init__(self, status_code, *, text="", payload=None, content_type=""):
        self.status_code = status_code
        self._payload = payload
        if payload is not None:
            text = json.dumps(payload)
            content_type = content_type or "application/json"
        self.text = text
        self.content = text.encode("utf-8")
        self.headers = {"content-type": content_type}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _install(monkeypatch, handler):
    """Route curl_cffi.requests.get through ``handler(url) -> _FakeResponse``."""
    import curl_cffi

    def fake_get(url, **kwargs):
        return handler(url)

    monkeypatch.setattr(curl_cffi.requests, "get", fake_get)


def test_chatgpt_fetch_extracts_from_share_page(monkeypatch: pytest.MonkeyPatch) -> None:
    html = (FIXTURES / "chatgpt_share_page.html").read_text(encoding="utf-8")
    calls: list[str] = []

    def handler(url: str) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(200, text=html, content_type="text/html")

    _install(monkeypatch, handler)
    fetched = fetch_share(parse_share_link(CHATGPT_URL))
    assert fetched.title == "Smoke test capabilities"
    assert isinstance(fetched.payload["mapping"], dict)
    assert calls == [CHATGPT_URL], "a successful page parse must not hit backend-api"


def test_chatgpt_falls_back_to_backend_api_on_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"title": "Recovered", "current_node": "n1", "mapping": {"n1": {}}}
    calls: list[str] = []

    def handler(url: str) -> _FakeResponse:
        calls.append(url)
        if "/share/" in url and "backend-api" not in url:
            return _FakeResponse(403, text=CLOUDFLARE_HTML, content_type="text/html")
        return _FakeResponse(200, payload=payload)

    _install(monkeypatch, handler)
    fetched = fetch_share(parse_share_link(CHATGPT_URL))
    assert fetched.title == "Recovered"
    assert any("backend-api" in c for c in calls)


def test_chatgpt_raises_when_both_page_and_backend_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(url: str) -> _FakeResponse:
        return _FakeResponse(403, text=CLOUDFLARE_HTML, content_type="text/html")

    _install(monkeypatch, handler)
    with pytest.raises(ShareFetchError, match="backend endpoint returned HTTP 403"):
        fetch_share(parse_share_link(CHATGPT_URL))


def test_claude_fetch_reads_snapshot_json(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads(
        (FIXTURES / "claude_share_snapshot.json").read_text(encoding="utf-8")
    )
    calls: list[str] = []

    def handler(url: str) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(200, payload=payload)

    _install(monkeypatch, handler)
    fetched = fetch_share(parse_share_link(CLAUDE_URL))
    assert fetched.title == "Claude capabilities and chat share link formatting"
    assert isinstance(fetched.payload["chat_messages"], list)
    assert calls == ["https://claude.ai/api/chat_snapshots/" + parse_share_link(CLAUDE_URL).share_id]


def test_claude_interstitial_is_reported_not_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A 200 that is HTML (anti-bot challenge), not the snapshot JSON.
    def handler(url: str) -> _FakeResponse:
        return _FakeResponse(200, text=CLOUDFLARE_HTML, content_type="text/html")

    _install(monkeypatch, handler)
    with pytest.raises(ShareFetchError, match="did not return the share snapshot"):
        fetch_share(parse_share_link(CLAUDE_URL))


def test_claude_http_error_diagnosed(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(url: str) -> _FakeResponse:
        return _FakeResponse(404, text="not found")

    _install(monkeypatch, handler)
    with pytest.raises(ShareFetchError, match="revoked"):
        fetch_share(parse_share_link(CLAUDE_URL))


def test_size_cap_rejects_oversized_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(url: str) -> _FakeResponse:
        return _FakeResponse(
            200, text="x" * (MAX_PAYLOAD_BYTES + 1), content_type="text/html"
        )

    _install(monkeypatch, handler)
    with pytest.raises(ShareFetchError, match="import cap"):
        fetch_share(parse_share_link(CHATGPT_URL))


def test_network_exception_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    import curl_cffi

    def boom(url, **kwargs):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(curl_cffi.requests, "get", boom)
    with pytest.raises(ShareFetchError, match="network error"):
        fetch_share(parse_share_link(CLAUDE_URL))


def test_unsupported_source_raises_before_any_fetch() -> None:
    """`fetch_share`'s guard, built directly rather than through the registry:
    no registered source is `supported=False` today, so parsing cannot produce
    one and the guard would otherwise go uncovered."""
    link = ShareLink(
        source="somewhere",
        share_id="abc",
        canonical_url="https://somewhere.example/share/abc",
        supported=False,
        unsupported_reason="that source exposes no transcript to fetch.",
    )
    with pytest.raises(UnsupportedSourceError, match="no transcript to fetch"):
        fetch_share(link)
