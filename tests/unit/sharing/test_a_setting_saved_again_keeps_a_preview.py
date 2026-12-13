"""A held Pull preview stays valid across a setting saved again at its value
(`sharing.md` § Preview validity: only a write that changes a published value
moves a key, and the preview signs the `settings` revision)."""

from __future__ import annotations

from pathlib import Path

from openphysics.sharing import operations

from install_lab import Share, node_rows
from sharing_lab import goal, node


def test_a_setting_saved_again_at_its_value_leaves_a_held_preview_valid(
    tmp_path: Path,
) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "X", "x0", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    ours.patch_config("workflow.max_rounds", 7)
    preview = share.preview_pull(ours, second)

    ours.patch_config("workflow.max_rounds", 7)

    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"
