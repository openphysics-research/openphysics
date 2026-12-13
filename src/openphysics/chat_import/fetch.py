"""Share-content fetching for the chat-transcript import pipeline.

One browser-profile HTTP transport (``curl_cffi`` impersonating Chrome) serves
every source: ``claude.ai`` answers its share API only for browser-fingerprint
TLS clients, and a single transport keeps the fetch path uniform. Fetches carry a
hard timeout and a payload size cap, and return the provider payload verbatim — cleanup is
the normalizer's job at init time.

Per source:

- ``chatgpt`` — GET the share page and decode the conversation from its
  turbo-stream hydration payload (:mod:`.turbo_stream`); fall back to the
  legacy ``backend-api/share/<id>`` JSON endpoint if the page yields nothing.
- ``claude`` — GET ``claude.ai/api/chat_snapshots/<uuid>`` as JSON.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..common import utc_now
from .links import ShareFetchError, ShareLink, UnsupportedSourceError
from .turbo_stream import TurboStreamError, extract_conversation

DEFAULT_TIMEOUT = 20.0
MAX_PAYLOAD_BYTES = 30_000_000
_USER_ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
_USER_ACCEPT_JSON = "application/json, text/plain, */*"


@dataclass(frozen=True, slots=True)
class FetchedShare:
    """A fetched share: the provider payload plus row-UI metadata."""

    link: ShareLink
    payload: dict[str, Any]
    title: str
    fetched_at: str


def _diagnose_status(status_code: int) -> str:
    if status_code == 404:
        return "share not found — the link may have been revoked"
    if status_code in (401, 403):
        return "the service refused the request (anti-bot challenge or private share)"
    if status_code == 429:
        return "rate limited by the service; wait a moment and retry"
    if 500 <= status_code <= 599:
        return "the service reported an internal error"
    return "unexpected response status"


def _get(url: str, *, accept: str, referer: str | None, timeout: float) -> Any:
    try:
        from curl_cffi import requests as curl_requests
    except ImportError as exc:  # pragma: no cover - environment guard
        raise ShareFetchError(
            "chat share-link fetching needs the curl_cffi package "
            "(install project dependencies)"
        ) from exc

    headers = {"Accept": accept}
    if referer:
        headers["Referer"] = referer
    try:
        response = curl_requests.get(
            url, headers=headers, impersonate="chrome", timeout=timeout
        )
    except Exception as exc:
        raise ShareFetchError(f"network error fetching {url}: {exc}") from exc
    if len(response.content) > MAX_PAYLOAD_BYTES:
        raise ShareFetchError(
            f"share content exceeds the {MAX_PAYLOAD_BYTES // 1_000_000} MB import cap"
        )
    return response


def fetch_share(link: ShareLink, *, timeout: float = DEFAULT_TIMEOUT) -> FetchedShare:
    """Fetch a supported share link's conversation payload."""
    if not link.supported:
        raise UnsupportedSourceError(
            link.unsupported_reason or f"{link.source} share links are not supported."
        )
    if link.source == "chatgpt":
        payload = _fetch_chatgpt(link, timeout=timeout)
        title = payload.get("title")
        return FetchedShare(
            link=link,
            payload=payload,
            title=title if isinstance(title, str) and title.strip() else "ChatGPT conversation",
            fetched_at=utc_now(),
        )
    if link.source == "claude":
        payload = _fetch_claude(link, timeout=timeout)
        title = payload.get("snapshot_name")
        return FetchedShare(
            link=link,
            payload=payload,
            title=title if isinstance(title, str) and title.strip() else "Claude conversation",
            fetched_at=utc_now(),
        )
    raise UnsupportedSourceError(f"No fetcher for source {link.source!r}.")


def _fetch_chatgpt(link: ShareLink, *, timeout: float) -> dict[str, Any]:
    response = _get(
        link.canonical_url, accept=_USER_ACCEPT_HTML, referer=None, timeout=timeout
    )
    page_error: str | None = None
    if response.status_code == 200:
        try:
            return extract_conversation(response.text)
        except TurboStreamError as exc:
            page_error = str(exc)
    else:
        page_error = (
            f"share page returned HTTP {response.status_code}: "
            f"{_diagnose_status(response.status_code)}"
        )

    endpoint = f"https://chatgpt.com/backend-api/share/{link.share_id}"
    api_response = _get(
        endpoint, accept=_USER_ACCEPT_JSON, referer=link.canonical_url, timeout=timeout
    )
    if api_response.status_code == 200:
        try:
            payload = api_response.json()
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("mapping"), dict):
            return payload
    raise ShareFetchError(
        f"could not extract the ChatGPT conversation: {page_error}; "
        f"backend endpoint returned HTTP {api_response.status_code} "
        f"({_diagnose_status(api_response.status_code)})"
    )


def _fetch_claude(link: ShareLink, *, timeout: float) -> dict[str, Any]:
    endpoint = f"https://claude.ai/api/chat_snapshots/{link.share_id}"
    response = _get(
        endpoint, accept=_USER_ACCEPT_JSON, referer=link.canonical_url, timeout=timeout
    )
    if response.status_code != 200:
        raise ShareFetchError(
            f"claude.ai share API returned HTTP {response.status_code}: "
            f"{_diagnose_status(response.status_code)}"
        )
    content_type = str(response.headers.get("content-type", ""))
    payload: Any = None
    if "json" in content_type:
        try:
            payload = response.json()
        except Exception:
            payload = None
    if not isinstance(payload, dict) or not isinstance(
        payload.get("chat_messages"), list
    ):
        raise ShareFetchError(
            "claude.ai did not return the share snapshot (the response was not "
            "conversation JSON — likely an anti-bot interstitial)"
        )
    return payload
