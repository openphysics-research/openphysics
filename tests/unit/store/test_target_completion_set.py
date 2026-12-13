"""The set a target-completion hash is taken over, against the live store.

``test_product_hash.py`` pins the pure function; these pin what the store feeds
it. The rule: any change to the *work* lapses the whole-work verdict, and
curation — which moves a prenode into the graph without changing what it says —
does not.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product

NODE_FIELDS = {
    "description": "the promoted claim",
    "content": "I(s) = ...",
    "dependencies": [],
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _hash(store, target) -> str | None:
    return store.live_product_hash(
        Product(kind="target_completion", ref=target["id"])
    )


def _target(store, *, label="Whole-work fixture"):
    return store.target_create(
        label=label, deliverables=["an analytic expression for the wall term"]
    )


def _prenode(store, target, *, stem, content="I(s) at one loop"):
    return store.store_prenode(
        label_stem=stem,
        description="the s-channel loop integral",
        content=content,
        target=target["id"],
        revision=target["revision"],
    ).draft.draft_handle


def _author_report(store, target, *, refs, round=0):
    store.upsert_communication(
        kind="report",
        role_set="writer",
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={
            "summary": "round done",
            "carries_products": True,
            "artifacts": [{"kind": "file", "ref": ref} for ref in refs],
        },
    )


def test_editing_a_prenodes_content_moves_the_hash(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, target, stem="s_channel")
    before = _hash(store, target)

    store.store_prenode(
        label_stem=handle,
        description="the s-channel loop integral",
        content="I(s) at TWO loops",
        target=target["id"],
        revision=target["revision"],
    )

    assert _hash(store, target) != before


def test_adding_a_prenode_moves_the_hash(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    _prenode(store, target, stem="s_channel")
    before = _hash(store, target)

    _prenode(store, target, stem="t_channel")

    assert _hash(store, target) != before


def test_abandoning_a_prenode_moves_the_hash(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, target, stem="s_channel")
    _prenode(store, target, stem="t_channel")
    before = _hash(store, target)

    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="superseded"
    )

    assert _hash(store, target) != before


def test_re_emitting_the_same_content_under_a_new_handle_moves_the_hash(
    project_root: Path,
) -> None:
    """Same claim, new identity: the set changed, so the verdict on the work as
    a whole is no longer the verdict on this work."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, target, stem="s_channel")
    before = _hash(store, target)

    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="re-emitted"
    )
    _prenode(store, target, stem="s_channel_v2")

    assert _hash(store, target) != before


def test_curation_leaves_the_hash_alone(project_root: Path) -> None:
    """Promotion moves work into the graph without changing it, and the husk
    keeps its content, so the resolved prenode stays in the set unchanged."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, target, stem="s_channel")
    before = _hash(store, target)

    store.store_node(
        label="PROMOTED", draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )

    assert _hash(store, target) == before


def test_a_file_product_entering_and_vanishing_moves_the_hash(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    empty = _hash(store, target)

    section = project_root / "write-up" / "section-1.md"
    section.parent.mkdir(parents=True, exist_ok=True)
    section.write_text("the introduction", encoding="utf-8")
    _author_report(store, target, refs=["write-up/section-1.md"])
    with_section = _hash(store, target)
    assert with_section != empty

    section.write_text("a different claim entirely", encoding="utf-8")
    assert _hash(store, target) != with_section

    section.unlink()
    # Gone from disk is gone from the work: the set is the empty one again.
    assert _hash(store, target) == empty


def test_a_critics_report_contributes_no_products(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    before = _hash(store, target)

    section = project_root / "write-up" / "section-1.md"
    section.parent.mkdir(parents=True, exist_ok=True)
    section.write_text("written by a critic, against its mandate", encoding="utf-8")
    store.upsert_communication(
        kind="report",
        role_set="writer-critic",
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={
            "summary": "round reviewed",
            "carries_products": False,
            "artifacts": [{"kind": "file", "ref": "write-up/section-1.md"}],
        },
    )

    assert _hash(store, target) == before


def test_editing_the_deliverables_moves_the_hash(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    before = _hash(store, target)

    store.target_update(
        target["id"],
        actor="human",
        deliverables=["an analytic expression AND a numerical cross-check"],
    )

    assert _hash(store, target) != before


def test_a_target_completion_is_judged_at_the_briefs_revision(
    project_root: Path,
) -> None:
    """Every serving surface hashes at the brief's revision; the write path did
    it at the target's **current** one, so a critic still alive after a bump was
    refused instead of landing a verdict at the revision it was serving."""
    store = ensure_project(project_root)
    target = _target(store)
    _prenode(store, target, stem="wall_term")
    store.target_update(target["id"], deliverables=["a different commitment"])
    bumped = store.target_get(target["id"])
    assert bumped["revision"] != target["revision"]

    with store._connect() as conn:
        prior = store._target_completion_hash_in_conn(
            conn, target_id=target["id"], revision=target["revision"]
        )
        current = store._target_completion_hash_in_conn(
            conn, target_id=target["id"], revision=bumped["revision"]
        )
    # The prenode belongs to the prior revision alone, so the two sets differ.
    assert prior != current

    row = store.judge_product(
        product_kind="target_completion",
        product_ref=target["id"],
        hash=prior,
        critic_role_set="writer-critic",
        verdict="NOISSUE",
        feedback="the work as it stood",
        round=0,
        target_id=target["id"],
        revision=target["revision"],
    )
    assert row["judged_hash"] == prior
    assert row["revision"] == target["revision"]


def test_a_target_completion_needs_a_revision_to_be_judged_at(
    project_root: Path,
) -> None:
    from openphysics.errors import ValidationError

    store = ensure_project(project_root)
    target = _target(store)
    with store._connect() as conn:
        digest = store._target_completion_hash_in_conn(
            conn, target_id=target["id"], revision=target["revision"]
        )
    try:
        store.judge_product(
            product_kind="target_completion",
            product_ref=target["id"],
            hash=digest,
            critic_role_set="writer-critic",
            verdict="NOISSUE",
            feedback="f",
            round=0,
            target_id=target["id"],
            revision=None,
        )
    except ValidationError as exc:
        assert "this brief carries no revision" in str(exc)
    else:
        raise AssertionError("a revision-less target completion must be refused")
