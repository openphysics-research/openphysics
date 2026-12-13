"""A page of `share.list_contents` reads a slice of a kept listing
(sharing.md § Agent permissions).

The tool reads the contents route's rows without `related`, which its formatter
does not print. The surface keeps that listing for the two materializations it
listed last, by the origin, the checkpoint and the materialization's source key,
at which a finished materialization never changes; every call still classifies
the checkpoint and takes its materialization, so a checkpoint that no longer
reads refuses as it would at a first call.
"""

from __future__ import annotations

import os
import shutil
import types
from pathlib import Path
from typing import Any

import pytest

from openphysics import formatting
from openphysics import sharing_surface as surface_module
from openphysics.errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    OriginUnavailableError,
)
from openphysics.mcp import share_tools
from openphysics.sharing_surface import SharingSurface

from install_lab import Share
from sharing_lab import goal, node, write


def _theirs(share: Share, name: str, labels: tuple[str, ...]) -> str:
    """A checkpoint of a workspace holding a Goal, a chain of nodes named
    ``labels``, a guidance entry and a write-up file: its id."""
    store = share.workspace(name)
    target = goal(store, "G")
    previous: tuple[str, ...] = ()
    for label in labels:
        node(store, label, f"{label} holds", target, dependencies=previous)
        previous = (label,)
    store.update_project_guidance([{"title": "Units", "content": "Natural units."}])
    write(store, "write-up/intro.tex", f"{name}\n")
    return share.push(store)


@pytest.fixture()
def lab(tmp_path: Path) -> types.SimpleNamespace:
    share = Share(tmp_path)
    checkpoints = [
        _theirs(share, "first", ("A", "B", "C", "D", "E")),
        _theirs(share, "second", ("P", "Q")),
        _theirs(share, "third", ("X",)),
    ]
    ours = share.workspace("ours")
    return types.SimpleNamespace(
        share=share,
        checkpoints=checkpoints,
        ours=ours,
        surface=SharingSurface(ours, ours.paths),
    )


@pytest.fixture()
def payload_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each read of a checkpoint side's payloads the surface makes, by the
    side's label."""
    reads: list[str] = []
    real = surface_module.state_payloads

    def counted(state: Any) -> Any:
        reads.append(state.label)
        return real(state)

    monkeypatch.setattr(surface_module, "state_payloads", counted)
    return reads


class _Backend:
    """What the tool reads of the backend: the surface's contents, the
    formatters, and a page of two rows."""

    def __init__(self, surface: SharingSurface) -> None:
        self._surface = surface
        self.formatting = formatting
        self.store = types.SimpleNamespace(
            load_config=lambda: {"summaries": {"nodes_by_status_page_size": 2}}
        )

    def sharing_contents(self, origin_id: str, checkpoint_id: str, **options: Any) -> Any:
        return self._surface.contents(origin_id, checkpoint_id, **options)


def _tool(backend: _Backend, **arguments: Any) -> str:
    call = getattr(share_tools.share_list_contents, "__wrapped__", share_tools.share_list_contents)
    return call(backend, **arguments)


def test_the_pages_of_a_family_and_the_families_read_the_payloads_once(
    lab: types.SimpleNamespace, payload_reads: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _Backend(lab.surface)
    origin_id, checkpoint = lab.share.origin_id, lab.checkpoints[0]

    def unexpected_references(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A contents page read unit references")

    monkeypatch.setattr(surface_module, "unit_references", unexpected_references)

    first = _tool(backend, origin_id=origin_id, checkpoint_id=checkpoint, family="node")
    second = _tool(backend, origin_id=origin_id, checkpoint_id=checkpoint, family="node", offset=2)
    families = _tool(backend, origin_id=origin_id, checkpoint_id=checkpoint)

    assert payload_reads == [f"{origin_id}:{checkpoint}"]
    assert "- A (" in first and "- C (" in second and "- node: 5" in families


def _less_related(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in row.items() if key != "related"} for row in rows]


def test_the_rows_without_related_are_the_routes_less_that_key_built_or_kept(
    lab: types.SimpleNamespace, payload_reads: list[str]
) -> None:
    origin_id, checkpoint = lab.share.origin_id, lab.checkpoints[0]
    route = lab.surface.contents(origin_id, checkpoint)
    assert any(row["related"] for row in route["units"])

    built = lab.surface.contents(origin_id, checkpoint, related=False)
    kept = lab.surface.contents(origin_id, checkpoint, related=False)

    assert built["units"] == kept["units"] == _less_related(route["units"])
    assert {key: built[key] for key in built if key != "units"} == {
        key: route[key] for key in route if key != "units"
    }
    assert payload_reads == [f"{origin_id}:{checkpoint}"] * 2
    (listing,) = lab.surface._contents.values()
    assert all(isinstance(cell, str) for row in listing for cell in row)


def test_a_third_listing_evicts_the_least_recently_listed_checkpoint(
    lab: types.SimpleNamespace, payload_reads: list[str]
) -> None:
    origin_id = lab.share.origin_id
    first, second, third = lab.checkpoints

    def names(checkpoint: str) -> list[str]:
        units = lab.surface.contents(origin_id, checkpoint, related=False)["units"]
        return sorted(row["name"] for row in units if row["family"] == "node")

    assert names(first) == ["A", "B", "C", "D", "E"]
    assert names(second) == ["P", "Q"]
    assert names(first) == ["A", "B", "C", "D", "E"]
    assert len(payload_reads) == 2
    assert names(third) == ["X"]
    assert names(second) == ["P", "Q"]
    assert len(payload_reads) == 4
    assert names(first) == ["A", "B", "C", "D", "E"]
    assert payload_reads[-1] == f"{origin_id}:{first}"


def test_a_database_delivered_again_in_a_new_file_is_listed_again(
    lab: types.SimpleNamespace, payload_reads: list[str]
) -> None:
    """A transport that writes the database again as a new file of the same
    bytes moves its source key, and the listing is built again."""
    origin_id, checkpoint = lab.share.origin_id, lab.checkpoints[0]
    before = lab.surface.contents(origin_id, checkpoint, related=False)
    path = lab.share.origin.database_path(checkpoint)
    again = path.with_name("delivered-again")
    shutil.copyfile(path, again)
    os.replace(again, path)

    after = lab.surface.contents(origin_id, checkpoint, related=False)

    assert after["units"] == before["units"]
    assert len(payload_reads) == 2


def _refusal(call: Any) -> type[BaseException]:
    with pytest.raises(Exception) as refused:
        call()
    return type(refused.value)


@pytest.mark.parametrize(
    ("change", "refused"),
    [
        ("folder gone", OriginUnavailableError),
        ("manifest no longer reads", CheckpointInvalidError),
        ("database cut short", CheckpointIncompleteError),
    ],
)
def test_a_kept_listing_answers_no_checkpoint_that_no_longer_reads(
    lab: types.SimpleNamespace, change: str, refused: type[BaseException]
) -> None:
    origin_id, checkpoint = lab.share.origin_id, lab.checkpoints[0]
    lab.surface.contents(origin_id, checkpoint, related=False)
    origin = lab.share.origin
    if change == "folder gone":
        os.rename(origin.root, origin.root.with_name("moved"))
    elif change == "manifest no longer reads":
        origin.checkpoint_path(checkpoint).write_bytes(b"{}")
    else:
        database = origin.database_path(checkpoint)
        whole = database.read_bytes()
        database.write_bytes(whole[: len(whole) // 2])

    whole_listing = _refusal(lambda: lab.surface.contents(origin_id, checkpoint))
    slim_listing = _refusal(lambda: lab.surface.contents(origin_id, checkpoint, related=False))

    assert whole_listing is slim_listing
    assert issubclass(slim_listing, refused)


def test_a_kept_index_still_serves_after_a_share_import_object_is_gone(tmp_path: Path) -> None:
    import hashlib

    share = Share(tmp_path)
    theirs, ours = share.workspace("theirs"), share.workspace("ours")
    root = "openphysics-imports/transcripts/chat"
    metadata = b'{"source":"claude","title":"Chat","turn_count":3}'
    write(theirs, f"{root}/transcript.md", "# Chat")
    write(theirs, f"{root}/import.json", metadata.decode())
    theirs.set_onboarded_transcripts([{
        "import_id": "imp-2222222222222222", "share_url": "https://example.test/share/1",
        "source": "claude", "status": "imported", "build_policy": "do_not_build", "dir": root,
    }])
    checkpoint = share.push(theirs)
    surface = SharingSurface(ours, ours.paths)
    kept = surface.contents(share.origin_id, checkpoint, related=False)
    assert any(row["family"] == "imported_material" for row in kept["units"])

    share.origin.object_path(hashlib.sha256(metadata).hexdigest()).unlink()

    with pytest.raises(CheckpointIncompleteError):
        surface.contents(share.origin_id, checkpoint)
    assert surface.contents(share.origin_id, checkpoint, related=False) == kept


def test_a_kept_index_carries_the_database_warning(
    lab: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, payload_reads: list[str],
) -> None:
    import lzma

    from openphysics.sharing import discovery

    origin_id, checkpoint = lab.share.origin_id, lab.checkpoints[0]
    path = lab.share.origin.database_path(checkpoint)
    original = path.read_bytes()
    rewritten = lzma.compress(lzma.decompress(original), preset=1)
    assert rewritten != original
    path.write_bytes(rewritten)
    monkeypatch.setattr(discovery, "utc_now", lambda: "2026-12-05T10:00:00Z")
    with pytest.raises(CheckpointIncompleteError):
        lab.surface.contents(origin_id, checkpoint, related=False)

    monkeypatch.setattr(discovery, "utc_now", lambda: "2026-12-05T10:00:30Z")
    first = lab.surface.contents(origin_id, checkpoint, related=False)
    kept = lab.surface.contents(origin_id, checkpoint, related=False)
    assert first["database_modified"] and first["database_warning"]
    assert kept == first
    assert payload_reads == [f"{origin_id}:{checkpoint}"]
