"""A guidance save stamps only the entry it changes, so a Pull offers no entry
neither side touched (`sharing.md` §Preview validity; the `guidance_entry`
family publishes `updated_at` and `ordering`, and a Diff compares every field).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.store import project_guidance as guidance_module

from install_lab import Share


def _tick(store, entry_id: str) -> None:
    entries = store.get_project_guidance()["entries"]
    store.update_project_guidance(
        [{**entry, "enabled": entry["id"] != entry_id} for entry in entries], actor="human"
    )


def test_two_workspaces_that_each_tick_another_entry_are_offered_no_untouched_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    ours.update_project_guidance(
        [
            {"id": "ticked-by-us", "enabled": True, "content": "Use natural units."},
            {"id": "ticked-by-them", "enabled": True, "content": "Cite the paper."},
            {"id": "untouched", "enabled": True, "content": "Check the signs."},
        ],
        actor="human",
    )
    theirs = share.workspace("theirs")
    share.pull(theirs, share.push(ours))

    # Each side's save a few seconds apart, as two people's ticks are, and
    # each the whole list it read with its one tick: a row named and unchanged
    # is to read as one not named.
    monkeypatch.setattr(guidance_module, "utc_now", lambda: "2026-11-01T10:00:00Z")
    _tick(theirs, "ticked-by-them")
    monkeypatch.setattr(guidance_module, "utc_now", lambda: "2026-11-01T10:00:07Z")
    _tick(ours, "ticked-by-us")

    preview = share.preview_pull(ours, share.push(theirs))

    offered = {
        choice_id.removeprefix("unit:guidance_entry:"): choice.kind
        for choice_id, choice in preview.plan.choices.items()
        if choice_id.startswith("unit:guidance_entry:")
    }
    # Their tick arrives as an update; ours and the untouched entry are not
    # offered, and nothing is offered as alternatives.
    assert offered == {"ticked-by-them": "update"}


def test_a_tick_that_names_the_audience_the_entry_has_is_offered_to_no_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    ours.update_project_guidance(
        [{"id": "lesson", "enabled": True, "content": "Use natural units.",
          "tags": ["notation", "only-main", "units"]}],
        actor="human",
    )
    theirs = share.workspace("theirs")
    share.pull(theirs, share.push(ours))
    revision = theirs.get_revision("guidance")

    monkeypatch.setattr(guidance_module, "utc_now", lambda: "2026-11-01T10:00:00Z")
    theirs.update_project_guidance([{"id": "lesson", "audience": ["main"]}], actor="human")

    assert theirs.get_revision("guidance") == revision
    preview = share.preview_pull(ours, share.push(theirs))
    assert [
        choice_id
        for choice_id in preview.plan.choices
        if choice_id.startswith("unit:guidance_entry:")
    ] == []
