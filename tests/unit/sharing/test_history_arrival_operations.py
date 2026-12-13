"""A Pull, a Revisit and a Move Base preview over a history one of whose
manifests has not arrived.

The history is `conftest.py`'s `twelve_rounds`: Ada and Bob pulling each
other's newest checkpoint in turn, every copy kept both. Its first checkpoint,
Ada's first Push, is in the lineage of every later one; with its manifest moved
away, each preview the next puller asks for refuses with
`CheckpointIncompleteError`, in the sentence `history.py` refuses with, naming
the manifest, and returns no preview; the draft, the workspace's inputs, the
install marker and the staging directory are as they were. With the manifest
back, the same call answers a preview.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from openphysics.errors import CheckpointIncompleteError
from openphysics.sharing import bookkeeping
from openphysics.sharing.capture import workspace_signature
from openphysics.sharing.install import staging_root
from openphysics.sharing.origin import OriginStore


@contextlib.contextmanager
def _moved_away(origin: OriginStore, checkpoint: str) -> Iterator[None]:
    """The checkpoint's manifest moved out of its place for the block."""
    path = origin.checkpoint_path(checkpoint)
    away = path.with_name("checkpoint.json.away")
    path.rename(away)
    try:
        yield
    finally:
        away.rename(path)


def _first(origin: OriginStore) -> str:
    """The origin's one checkpoint that names no source."""
    (first,) = (
        checkpoint
        for checkpoint in origin.list_checkpoint_ids()
        if not origin.read_checkpoint(checkpoint).manifest.provenance
    )
    return first


def _state(rounds: Any) -> tuple[Any, ...]:
    """What a refused preview leaves as it was: the puller's draft, its
    workspace's input signature, the install marker and the staging
    directory's entries."""
    store = rounds.puller
    staging = staging_root(store.paths)
    return (
        bookkeeping.read_draft(store, rounds.share.origin_id),
        workspace_signature(store, store.paths, rounds.share.draft(store).scope),
        store.get_sharing_install_state(),
        sorted(entry.name for entry in staging.iterdir()) if staging.is_dir() else [],
    )


_PREVIEWS: dict[str, Callable[[Any], Any]] = {
    "pull": lambda rounds: rounds.share.preview_pull(rounds.puller, rounds.newest),
    "revisit": lambda rounds: rounds.share.preview_pull(rounds.puller, rounds.newest, revisit=True),
    "move_base": lambda rounds: rounds.share.preview_move_base(rounds.puller, rounds.newest),
}


@pytest.mark.parametrize("operation", sorted(_PREVIEWS))
def test_a_preview_over_a_history_whose_manifest_has_not_arrived_refuses_and_leaves_everything_as_it_was(
    twelve_rounds: Any, operation: str
) -> None:
    preview = _PREVIEWS[operation]
    first = _first(twelve_rounds.share.origin)
    before = _state(twelve_rounds)
    with _moved_away(twelve_rounds.share.origin, first):
        with pytest.raises(
            CheckpointIncompleteError,
            match=f"^the history this operation reads has not arrived yet: .*{first[:12]}",
        ):
            preview(twelve_rounds)
        assert _state(twelve_rounds) == before
    answered = preview(twelve_rounds)
    assert answered.plan is not None and not answered.noop
    assert _state(twelve_rounds) == before
