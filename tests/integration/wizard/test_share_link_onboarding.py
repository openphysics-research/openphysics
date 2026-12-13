"""Share-link import: a pasted chat link imports through
``POST /literature/import`` into ``openphysics-imports/transcripts/``, lands
the imported-transcripts manifest, and seeds one draft review target per
transcript; the prefetch endpoint answers on an initialized project. Fetches
are faked — no network in tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.chat_import import FetchedShare, ShareFetchError
from openphysics.chat_import.prefetch import SharePrefetchCache
from openphysics.daemon import create_app
from openphysics.service import BackendService

STEP1 = {"provider": "claude_code", "assistant_orchestrator": "split"}
CHATGPT_URL = "https://chatgpt.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CLAUDE_URL = "https://claude.ai/share/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
UNREGISTERED_URL = "https://share.notes.example/gCIl5T5btB4y"
REVIEW_PREFIX = "Review transcript: "

CHATGPT_PAYLOAD = {
    "title": "Pole structure of the 4-point amplitude",
    "current_node": "n2",
    "default_model_slug": "gpt-5",
    "mapping": {
        "n0": {"id": "n0", "parent": None, "children": ["n1"], "message": None},
        "n1": {
            "id": "n1",
            "parent": "n0",
            "children": ["n2"],
            "message": {
                "author": {"role": "user"},
                "content": {"content_type": "text", "parts": ["Where are the poles?"]},
                "recipient": "all",
                "metadata": {},
            },
        },
        "n2": {
            "id": "n2",
            "parent": "n1",
            "children": [],
            "message": {
                "author": {"role": "assistant"},
                "content": {
                    "content_type": "text",
                    "parts": [r"At \(s = m^2\), from the exchange diagram."],
                },
                "recipient": "all",
                "metadata": {},
            },
        },
    },
}

CLAUDE_PAYLOAD = {
    "snapshot_name": "Green's function cuts",
    "created_at": "2026-07-01T09:00:00Z",
    "chat_messages": [
        {"sender": "human", "index": 0, "text": "Explain the cut structure."},
        {"sender": "assistant", "index": 1, "text": "The discontinuity factorizes."},
    ],
}


def _fake_fetcher(link, *, timeout=20.0):
    if link.source == "chatgpt":
        return FetchedShare(
            link=link,
            payload=CHATGPT_PAYLOAD,
            title=CHATGPT_PAYLOAD["title"],
            fetched_at="2026-07-02T12:00:00Z",
        )
    if link.source == "claude":
        return FetchedShare(
            link=link,
            payload=CLAUDE_PAYLOAD,
            title=CLAUDE_PAYLOAD["snapshot_name"],
            fetched_at="2026-07-02T12:00:00Z",
        )
    raise ShareFetchError(f"unexpected source {link.source}")


@pytest.fixture()
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> SharePrefetchCache:
    cache = SharePrefetchCache(fetcher=_fake_fetcher)
    monkeypatch.setattr(
        "openphysics.chat_import.prefetch.shared_prefetch_cache", cache
    )
    return cache


def _initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    response = client.post("/project/initialize", json=STEP1)
    assert response.status_code == 200, response.text
    return backend, client


def _import_links(client: TestClient, *urls: str) -> list[dict]:
    response = client.post("/literature/import", json={"share_links": list(urls)})
    assert response.status_code == 200, response.text
    return response.json()["transcripts"]


def _reviews(client: TestClient) -> dict[str, dict]:
    return {
        t["label"]: t
        for t in client.get("/targets").json()
        if t["label"].startswith(REVIEW_PREFIX)
    }


def test_share_links_import_manifest_and_seed_review_targets(
    project_root: Path, fake_cache: SharePrefetchCache
) -> None:
    _, client = _initialized(project_root)

    # Fetch-on-add (the Literature panel's staging) warms the cache the import
    # then consumes.
    prefetch = client.post(
        "/wizard/share-link/prefetch", json={"url": CHATGPT_URL}
    ).json()
    assert prefetch["status"] == "ok"
    assert prefetch["title"] == "Pole structure of the 4-point amplitude"
    assert prefetch["source"] == "chatgpt"

    outcomes = _import_links(client, CHATGPT_URL, CLAUDE_URL)
    assert [o["status"] for o in outcomes] == ["imported", "imported"]

    # Files land under openphysics-imports/transcripts/<slug>/.
    chat_dir = (
        project_root
        / "openphysics-imports"
        / "transcripts"
        / "pole-structure-of-the-4-point-amplitude"
    )
    transcript = (chat_dir / "transcript.md").read_text(encoding="utf-8")
    assert transcript.startswith("# Pole structure of the 4-point amplitude")
    assert "$s = m^2$" in transcript  # math delimiters normalized
    raw = json.loads((chat_dir / "raw.json").read_text(encoding="utf-8"))
    assert raw["mapping"]["n1"]["message"]["content"]["parts"] == [
        "Where are the poles?"
    ]
    meta = json.loads((chat_dir / "import.json").read_text(encoding="utf-8"))
    assert meta["source"] == "chatgpt"
    assert meta["share_url"] == CHATGPT_URL
    assert meta["turn_count"] == 2

    # The manifest is surfaced by the wizard state-read.
    manifest = client.get("/project/wizard-state").json()["onboarded_transcripts"]
    assert {m["title"] for m in manifest} == {
        "Pole structure of the 4-point amplitude",
        "Green's function cuts",
    }

    # One draft review target per transcript, artifact = the cleaned copy,
    # with a deliverable so it can be accepted as-is.
    reviews = _reviews(client)
    assert set(reviews) == {
        f"{REVIEW_PREFIX}Pole structure of the 4-point amplitude",
        f"{REVIEW_PREFIX}Green's function cuts",
    }
    for target in reviews.values():
        assert target["state"] == "draft"
        assert target["deliverables"]
        assert target["suggested_artifacts"][0].endswith("transcript.md")


def test_prefetch_needs_an_initialized_project(
    project_root: Path, fake_cache: SharePrefetchCache
) -> None:
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    response = client.post("/wizard/share-link/prefetch", json={"url": CHATGPT_URL})
    assert response.status_code == 409


def test_unfetchable_links_report_without_failing_the_import(
    project_root: Path, fake_cache: SharePrefetchCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two ways a link fails — the host is not in the registry, and the share
    itself is gone — and neither takes the import down with it."""

    def failing_fetcher(link, *, timeout=20.0):
        raise ShareFetchError("share not found — the link may have been revoked")

    monkeypatch.setattr(fake_cache, "_fetcher", failing_fetcher)
    _, client = _initialized(project_root)

    outcomes = _import_links(client, UNREGISTERED_URL, CHATGPT_URL)
    errors = [o["error"] for o in outcomes]
    assert all(o["status"] == "failed" for o in outcomes), outcomes
    assert any("Supported" in (e or "") for e in errors), errors
    assert any("revoked" in (e or "") for e in errors), errors

    # Failures land in the manifest too (the panels show what did not import)
    # but seed no review targets and write no transcript folders.
    manifest = client.get("/project/wizard-state").json()["onboarded_transcripts"]
    assert {m["status"] for m in manifest} == {"failed"}
    assert not (project_root / "openphysics-imports" / "transcripts").exists()
    assert _reviews(client) == {}


def test_a_retried_link_replaces_its_failed_row(
    project_root: Path, fake_cache: SharePrefetchCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link that failed once is not a duplicate of itself: pasting it again
    retries, and the success supersedes the failed row, so the manifest holds
    one row per conversation."""
    working = fake_cache._fetcher

    def failing_fetcher(link, *, timeout=20.0):
        raise ShareFetchError("temporary outage")

    monkeypatch.setattr(fake_cache, "_fetcher", failing_fetcher)
    _, client = _initialized(project_root)
    assert [o["status"] for o in _import_links(client, CHATGPT_URL)] == ["failed"]

    monkeypatch.setattr(fake_cache, "_fetcher", working)
    assert [o["status"] for o in _import_links(client, CHATGPT_URL)] == ["imported"]

    manifest = client.get("/project/wizard-state").json()["onboarded_transcripts"]
    assert [(m["share_url"], m["status"]) for m in manifest] == [
        (CHATGPT_URL, "imported")
    ]
    assert len(_reviews(client)) == 1


def test_removing_a_transcript_deletes_its_directory_and_seed(
    project_root: Path, fake_cache: SharePrefetchCache
) -> None:
    _, client = _initialized(project_root)
    _import_links(client, CHATGPT_URL, CLAUDE_URL)

    response = client.post(
        "/literature/material-remove",
        json={"kind": "transcript", "key": CHATGPT_URL},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "deleted"

    transcripts_root = project_root / "openphysics-imports" / "transcripts"
    assert not (transcripts_root / "pole-structure-of-the-4-point-amplitude").exists()
    assert (transcripts_root / "green-s-function-cuts").is_dir()
    manifest = client.get("/project/wizard-state").json()["onboarded_transcripts"]
    assert [m["title"] for m in manifest] == ["Green's function cuts"]
    assert list(_reviews(client)) == [f"{REVIEW_PREFIX}Green's function cuts"]


def test_removing_a_failed_row_drops_it(
    project_root: Path, fake_cache: SharePrefetchCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_fetcher(link, *, timeout=20.0):
        raise ShareFetchError("revoked")

    monkeypatch.setattr(fake_cache, "_fetcher", failing_fetcher)
    _, client = _initialized(project_root)
    _import_links(client, CHATGPT_URL)

    response = client.post(
        "/literature/material-remove",
        json={"kind": "transcript", "key": CHATGPT_URL},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "none"
    assert client.get("/project/wizard-state").json()["onboarded_transcripts"] == []


def test_prefetch_endpoint_validates_and_reports_a_link_it_cannot_take(
    project_root: Path, fake_cache: SharePrefetchCache
) -> None:
    _, client = _initialized(project_root)

    assert client.post("/wizard/share-link/prefetch", json={}).status_code == 422

    # A chat host outside the registry and a plain URL are the same answer: the
    # daemon fetches only from the hosts it knows, and the row says which.
    for url in (UNREGISTERED_URL, "https://example.com/x"):
        row = client.post(
            "/wizard/share-link/prefetch", json={"url": url}
        ).json()
        assert row["status"] == "error", url
        assert "Supported" in (row["error"] or ""), url
