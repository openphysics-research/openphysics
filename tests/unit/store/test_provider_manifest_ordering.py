"""Newest-first ordering on ``provider_artifact_manifests``.

"Newest" is the row that committed last. ``generated_at`` cannot say which
row that is: it is read before the writer takes the ``BEGIN IMMEDIATE`` lock
and it has second granularity, so a writer that stamps just before a second
boundary and then waits on the lock commits last carrying the earlier stamp.
Every newest-first read here ranks on ``rowid``, which SQLite assigns while
the lock is held.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.store import ensure_project, provider_manifests


def _record(store, index: int, *, key: str, provider: str = "claude_code") -> str:
    stored = store.record_provider_artifact_manifest(
        provider=provider,
        provider_adapter_version=f"{provider}:0.1",
        staffing_snapshot=[],
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash=f"source-{index}",
        provider_inputs_hash=f"provider-{index}",
        stale_check_hash=f"stale-{index}",
        diagnostics=[],
        manifest={
            "manifest_version": 2,
            "composition": {
                "bundle_subscriptions": [
                    {
                        "key": key,
                        "roles": [key],
                        "status_instructions": [f"instruction-{index}"],
                    }
                ],
                "bundle_hashes": {f"staff.{key}": f"hash-{index}"},
            },
        },
    )
    return str(stored["manifest_id"])


@pytest.fixture()
def stamps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hand out ``generated_at`` stamps in call order, from a fixed list.

    The pre-lock read is the whole mechanism: the sequence a writer pair
    produces is the sequence of clock readings, not the sequence of commits.
    """
    queue: list[str] = []

    def fake_utc_now() -> str:
        return queue.pop(0)

    monkeypatch.setattr(provider_manifests, "utc_now", fake_utc_now)
    return queue


def test_last_committed_row_is_newest_across_a_second_boundary(
    project_root: Path, stamps: list[str]
) -> None:
    # The second writer read its clock before the boundary the first crossed,
    # then waited on the write lock — so it commits last carrying the earlier
    # stamp.
    stamps.extend(["2026-08-22T12:00:01+00:00", "2026-08-22T12:00:00+00:00"])
    store = ensure_project(project_root)
    _record(store, 0, key="assistant")
    last = _record(store, 1, key="orchestrator")

    assert store.newest_provider_artifact_manifest_id() == last
    assert store.list_provider_artifact_manifests(limit=1)[0]["manifest_id"] == last
    assert store.list_provider_artifact_manifest_summaries(limit=1)[0][
        "manifest_id"
    ] == last


def test_keying_spine_resolves_against_the_last_committed_row(
    project_root: Path, stamps: list[str]
) -> None:
    # Both rows declare `orchestrator`; the entry that resolves it is the one
    # the last-committed manifest carries.
    stamps.extend(["2026-08-22T12:00:01+00:00", "2026-08-22T12:00:00+00:00"])
    store = ensure_project(project_root)
    _record(store, 0, key="orchestrator")
    _record(store, 1, key="orchestrator")

    entries = store.list_manifest_role_set_entries()
    assert [entry["status_instructions"] for entry in entries] == [
        ["instruction-1"],
        ["instruction-0"],
    ]
    assert store.current_bundle_hash("orchestrator") == "hash-1"


def test_retention_slims_the_oldest_committed_rows(
    project_root: Path, stamps: list[str]
) -> None:
    # Slimming keeps the newest `_KEEP_FULL_MANIFESTS` rows, and "newest" is
    # the same commit ordering the spine reads.
    total = provider_manifests._KEEP_FULL_MANIFESTS + 1
    stamps.extend(
        f"2026-08-22T12:00:{total - index - 1:02d}+00:00" for index in range(total)
    )
    store = ensure_project(project_root)
    ids = [_record(store, index, key=f"key-{index}") for index in range(total)]

    rows = store.list_provider_artifact_manifests(limit=-1, provider="claude_code")
    assert [row["manifest_id"] for row in rows] == list(reversed(ids))
    assert not rows[0]["manifest"].get("slimmed")
    assert rows[-1]["manifest"].get("slimmed") is True
