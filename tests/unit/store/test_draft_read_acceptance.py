"""DF4-3 contract: a read surface accepts any node identity a write can mint.

A ``draft:`` handle is a first-class identity the write path mints
(``store_prenode`` → ``draft:<stem>``) and references everywhere else. The
history/read surfaces must resolve it, not reject it. ``get_node`` /
``get_node_full`` already route draft handles; this locks ``get_blame`` to the
same acceptance and guards against a regression back to ``allow_drafts=False``.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


def _mint_draft(store: object) -> str:
    result = store.store_prenode(
        label_stem="blame_target",
        description="A drafted result",
        content="x = 1",
    )
    assert result.draft is not None
    return result.draft.draft_handle


def test_get_blame_accepts_a_minted_draft_handle(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _mint_draft(store)

    blame = store.get_blame(handle)

    assert blame["label"] == handle
    # the write that minted the draft logged a `create` entry → real history,
    # not merely a non-erroring resolve.
    assert blame["created"] is not None


def test_read_surfaces_accept_a_minted_draft_handle(project_root: Path) -> None:
    """The acceptance relationship as a whole: no read refuses a minted identity."""
    store = ensure_project(project_root)
    handle = _mint_draft(store)

    # None of these raise NotFoundError on the minted identity.
    store.get_node(handle)
    store.get_node_full(handle)
    store.get_blame(handle)


def test_draft_read_carries_the_prenode_body(project_root: Path) -> None:
    """A draft read returns the body, not just handle metadata.

    The Calculator-Critic judges a prenode's content and the Curator transcribes
    it into ``store_node``; both address it by handle, so a read that returned
    only handle metadata left the content unreachable from any MCP tool.
    """
    store = ensure_project(project_root)
    handle = _mint_draft(store)

    record = store.get_node(handle)

    assert record.description == "A drafted result"
    assert record.content == "x = 1"


def test_resolved_draft_still_carries_the_husk_body(project_root: Path, make_curatable) -> None:
    """Resolution leaves ``origin_node_id`` set, so the body is still readable.

    Only ``_abandon_draft`` nulls the origin. ``husk_prenode_labels`` depends on
    the surviving link, so a resolved draft keeps the husk row the promotion left
    behind — and with it both body fields.
    """
    store = ensure_project(project_root)
    handle = _mint_draft(store)
    make_curatable(store, handle)
    for label in ("RESOLVED_A", "RESOLVED_B"):
        store.store_node(
            label=label,
            description="promoted",
            content="c",
            draft_handle=handle,
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
        )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="agent"
    )

    record = store.get_node(handle)

    assert record.resolution_state == "resolved"
    assert record.description == "A drafted result"
    assert record.content == "x = 1"


def test_draft_description_survives_a_deleted_origin_node(project_root: Path) -> None:
    """``description`` reads off the handle row, so it outlives the node row.

    ``draft_handles.origin_node_id`` is ``ON DELETE SET NULL``; the handle keeps
    its own ``description`` column, while ``content`` lives only on the node.
    """
    store = ensure_project(project_root)
    handle = _mint_draft(store)
    store.delete_node(label=handle, actor="human")

    record = store.get_node(handle)

    assert record.description == "A drafted result"
    assert record.content is None
