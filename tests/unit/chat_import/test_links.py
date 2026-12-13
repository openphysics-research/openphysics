"""Unit tests for share-link parsing and the source registry."""

from __future__ import annotations

import pytest

from openphysics.chat_import import (
    ShareLinkError,
    parse_share_link,
)


def test_chatgpt_share_link_parses_and_canonicalizes() -> None:
    link = parse_share_link(
        "https://chatgpt.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa?utm_source=x#top"
    )
    assert link.source == "chatgpt"
    assert link.share_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert link.canonical_url == (
        "https://chatgpt.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    )
    assert link.supported is True


def test_legacy_chat_openai_host_and_missing_scheme() -> None:
    link = parse_share_link("chat.openai.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/")
    assert link.source == "chatgpt"
    assert link.canonical_url.startswith("https://chatgpt.com/share/")


def test_claude_share_link_parses() -> None:
    link = parse_share_link(
        "https://claude.ai/share/BBBBBBBB-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    )
    assert link.source == "claude"
    assert link.share_id == "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    assert link.supported is True


def test_an_unregistered_chat_host_is_refused_naming_what_is_supported() -> None:
    """The registry is an allowlist: a chat host it does not carry is refused
    like any other URL, and the refusal names the two hosts that work rather
    than leaving the user to guess."""
    for url in (
        "https://share.notes.example/gCIl5T5btB4y",
        "https://chat.example.com/share/fc32605e7e38",
    ):
        with pytest.raises(ShareLinkError) as caught:
            parse_share_link(url)
        assert "ChatGPT" in str(caught.value)
        assert "Claude" in str(caught.value)


def test_private_conversation_urls_are_rejected_with_guidance() -> None:
    with pytest.raises(ShareLinkError, match="Share → Copy link"):
        parse_share_link("https://chatgpt.com/c/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    with pytest.raises(ShareLinkError, match="Share → Copy link"):
        parse_share_link("https://claude.ai/chat/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def test_unknown_hosts_are_rejected() -> None:
    with pytest.raises(ShareLinkError, match="Supported"):
        parse_share_link("https://example.com/share/abcdef123456")
    with pytest.raises(ShareLinkError):
        parse_share_link("   ")
