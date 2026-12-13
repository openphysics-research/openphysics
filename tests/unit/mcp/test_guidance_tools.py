"""Unit tests for :mod:`openphysics.mcp.guidance_tools`."""

from __future__ import annotations

from types import SimpleNamespace


import openphysics.formatting as _formatting
from openphysics.mcp import guidance_tools
from openphysics.mcp.registry import collect_registry


class _RecordingStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list, str]] = []
        self.entries: list[dict] = []

    def propose_guidance_entries(self, entries, *, actor="agent"):
        # Mirror the merge contract: new entries (id absent from the store)
        # land pending (enabled=0); submitted entries upsert by id; rows the
        # caller does not submit survive. Existing-row preservation is covered
        # by the store-level tests; here we only need the merge/pending shape.
        submitted = list(entries)
        self.calls.append(("propose_guidance_entries", submitted, actor))
        index = {entry.get("id"): entry for entry in self.entries}
        for entry in submitted:
            merged = dict(entry)
            if entry.get("id") not in index:
                merged.setdefault("enabled", False)
            index[entry.get("id")] = merged
        self.entries = list(index.values())
        return {
            "guidance_id": "guidance",
            "rendered_path": "PROJECT_GUIDANCE.md",
            "entries": [dict(entry) for entry in self.entries],
        }

    def get_project_guidance(self):
        self.calls.append(("get_project_guidance", [], ""))
        return {
            "guidance_id": "guidance",
            "rendered_path": "PROJECT_GUIDANCE.md",
            "entries": [dict(entry) for entry in self.entries],
        }


def _backend() -> SimpleNamespace:
    return SimpleNamespace(store=_RecordingStore(), formatting=_formatting)


def test_guidance_propose_merges_entries_via_store_helper() -> None:
    backend = _backend()
    entries = [
        {"id": "g1", "title": "Naming", "content": "Use snake_case."},
        {"id": "g2", "title": "Units", "content": "SI by default."},
    ]
    text = guidance_tools.guidance_propose(backend, entries=entries)
    # The merge helper lands new lessons pending (enabled=0); the confirm prose
    # reports the resulting list state plus the not-in-effect count.
    assert "2 entries in the list" in text
    assert "2 not yet in effect" in text
    assert backend.store.calls[-1] == ("propose_guidance_entries", entries, "agent")


def test_guidance_propose_does_not_delete_unsubmitted_rows() -> None:
    """Merge semantics: a propose of one lesson leaves prior rows intact."""
    backend = _backend()
    guidance_tools.guidance_propose(
        backend, entries=[{"id": "g1", "content": "Use snake_case."}]
    )
    guidance_tools.guidance_propose(
        backend, entries=[{"id": "g2", "content": "SI by default."}]
    )
    ids = {entry["id"] for entry in backend.store.entries}
    assert ids == {"g1", "g2"}


def test_guidance_propose_passes_actor_agent_to_store() -> None:
    """MCP guidance.propose is the agent-driven path (principles.md §2.8).

    The store call must receive ``actor='agent'`` so new entries land with
    ``author_kind='agent'`` and the dashboard surfaces them as Lessons."""
    backend = _backend()
    guidance_tools.guidance_propose(
        backend,
        entries=[{"id": "g1", "content": "x"}],
    )
    _, _, actor = backend.store.calls[-1]
    assert actor == "agent"


def test_guidance_get_reads_back_the_stored_entries() -> None:
    backend = _backend()
    entries = [
        {"id": "g1", "title": "Naming", "content": "Use snake_case."},
    ]
    guidance_tools.guidance_propose(backend, entries=entries)

    text = guidance_tools.guidance_get_guidance(backend)

    # The read carries the id the documented refine loop keys on. A proposed
    # entry lands disabled, and a not-in-effect body must never read as live
    # guidance, so it is listed by its id alone.
    assert "g1" in text
    assert "Use snake_case." not in text
    assert backend.store.calls[-1][0] == "get_project_guidance"


def test_guidance_propose_rejects_authority_fields() -> None:
    """The agent surface is content-only: enabled / author_kind / ordering are
    user/server authority and are rejected at the tool boundary, never reaching
    the store — so the approval state is the server's decision whichever way it
    goes, not the caller's."""
    for bad in (
        {"content": "x", "enabled": True},
        {"content": "x", "author_kind": "human"},
        {"content": "x", "ordering": 3},
    ):
        backend = _backend()
        text = guidance_tools.guidance_propose(backend, entries=[bad])
        assert "guidance.propose rejected" in text
        # The store was never called — rejection happens before the write.
        assert backend.store.calls == []


def test_guidance_propose_rejects_empty_and_malformed() -> None:
    backend = _backend()
    for bad in ([], [{"content": "  "}], [{"title": "no content"}]):
        text = guidance_tools.guidance_propose(backend, entries=bad)
        assert "guidance.propose rejected" in text


def test_guidance_tools_registry_metadata() -> None:
    registry = collect_registry([guidance_tools])
    assert set(registry) == {"guidance.propose", "guidance.get_guidance"}
    for tool_id in ("guidance.propose", "guidance.get_guidance"):
        metadata, _ = registry[tool_id]
        assert metadata.classification == "guidance"
        assert metadata.namespace == "guidance"
        assert metadata.capability_owner is None
