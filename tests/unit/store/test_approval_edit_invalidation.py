"""A Critic verdict certifies the content it was cast against.

A judgment carries the hash of the substantive part of the product it was cast
against and *counts* only while that hash equals the product's live hash. No
ordering is needed: an edit after the judgment changes the hash, and a judgment
cast against a stale read is refused when it is written.

The substantive part of a prenode is ``content``, ``description``,
``paper_references``, and its direct dependencies — each by identity and by that
dependency's own content, one level and no further. A target-revision bump still
lapses every judgment of the prior revision, edited or not; neither rule subsumes
the other, so both are exercised here together with the metadata edits that must
*not* lapse a verdict.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product


CRITIC = "calculator-critic"
THRESHOLD = "MINOR"


def _approved(store, node_id: int) -> bool:
    return store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set=CRITIC,
        verdict_threshold=THRESHOLD,
    )


def _node_id(store, handle: str) -> int:
    with store._connect() as conn:
        return int(
            conn.execute(
                "SELECT node_id FROM nodes WHERE label = ?", (handle,)
            ).fetchone()["node_id"]
        )


def _seed(store):
    target = store.target_create(label="Edit invalidation fixture")
    draft = store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    handle = draft.draft.draft_handle
    return target, handle, _node_id(store, handle)


def _judge_and_close(store, target, handle, *, verdict="NOISSUE", round=1, hash=None):
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=hash if hash is not None else store.prenode_live_hash(handle),
        critic_role_set=CRITIC,
        verdict=verdict,
        feedback="reviewed",
        round=round,
        target_id=target["id"],
        revision=target["revision"],
    )
    report = store.upsert_communication(
        kind="report",
        role_set=CRITIC,
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={"summary": f"round {round} closed"},
    )
    store.close_round_judgments(
        critic_role_set=CRITIC,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )


def _reemit(store, target, handle, **overrides):
    """Re-emit the prenode under the same handle — the author's edit path."""
    fields = {
        "label_stem": handle.removeprefix("draft:"),
        "description": "s-channel loop integral",
        "content": "I(s) at one loop",
        "target": target["id"],
        "revision": target["revision"],
        "role_set": "calculator",
    }
    fields.update(overrides)
    store.store_prenode(**fields)


def test_content_edit_clears_the_verdict(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)
    assert _approved(store, node_id)

    _reemit(store, target, handle, content="I(s) corrected at one loop")
    assert not _approved(store, node_id)


def test_paper_reference_edit_clears_the_verdict(project_root: Path) -> None:
    """The Critic must check citations against the registered source, so
    swapping them invalidates that check as surely as changing the maths."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)

    _reemit(store, target, handle, paper_references=["Wald1984:wald.pdf:446:D.9"])
    assert not _approved(store, node_id)


def test_description_edit_clears_the_verdict(project_root: Path) -> None:
    """Inverted from the round-ordered rule this replaces. The description is
    part of what the Critic judges — it must summarize the content honestly, and
    the Critic's mandate says so — so a rewritten summary needs a fresh look."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)

    _reemit(store, target, handle, description="reworded summary")
    assert not _approved(store, node_id)


def test_a_same_round_edit_after_the_judgment_lapses_it(project_root: Path) -> None:
    """The race the round-ordered rule could not see. Authors and critics can
    interleave: the open-brief gate admits an author brief and its induced critic
    brief together, and an author still alive after filing can edit after the
    same-round critic judged. Round order with ``>=`` counted that as reviewed;
    the hash does not."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle, round=1)
    assert _approved(store, node_id)

    _reemit(store, target, handle, content="edited in the same round")
    assert not _approved(store, node_id)


def test_a_judgment_with_a_stale_hash_is_refused(project_root: Path) -> None:
    """The ETag flow: the surface that served the product returned its hash, and
    a verdict cast against a read the product has since moved past never lands."""
    store = ensure_project(project_root)
    target, handle, _ = _seed(store)
    stale = store.prenode_live_hash(handle)
    _reemit(store, target, handle, content="moved on before the verdict")

    with pytest.raises(ValidationError) as excinfo:
        _judge_and_close(store, target, handle, hash=stale)
    assert "changed after you read it" in str(excinfo.value)


def test_re_judging_after_an_edit_restores_approval(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)
    _reemit(store, target, handle, content="I(s) corrected at one loop")
    assert not _approved(store, node_id)

    _judge_and_close(store, target, handle, round=2)
    assert _approved(store, node_id)


def test_revision_bump_clears_an_unedited_prenode(project_root: Path) -> None:
    """The stranded-sibling case: one prenode's FATAL reopens the target, and a
    second prenode nobody touched must not keep standing approval into the
    fresh loop."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)
    assert _approved(store, node_id)

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    with store._connect() as conn:
        bumped = conn.execute(
            "SELECT revision FROM targets WHERE id = ?", (target["id"],)
        ).fetchone()["revision"]
    assert bumped == target["revision"] + 1
    assert not _approved(store, node_id)


def test_critic_may_retract_without_an_edit(project_root: Path) -> None:
    """Author pushback, not a fix: the Critic revises its own verdict and the
    later word governs, even though the prenode never changed."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle, verdict="SERIOUS", round=1)
    assert not _approved(store, node_id)

    _judge_and_close(store, target, handle, verdict="NOISSUE", round=2)
    assert _approved(store, node_id)


def test_a_revert_before_a_later_verdict_keeps_the_standing_one(
    project_root: Path,
) -> None:
    """The standing judgment counts again while it is still the critic's latest
    row: nothing intervened, and the content is what it certified."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)
    _reemit(store, target, handle, content="a detour")
    assert not _approved(store, node_id)

    _reemit(store, target, handle, content="I(s) at one loop")
    assert _approved(store, node_id)


def test_a_revert_does_not_revive_an_approval_past_a_failing_verdict(
    project_root: Path,
) -> None:
    """The latest row governs even when it does not count. Reverting to content
    an older verdict passed does not put that verdict back in force — the product
    needs a fresh one."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle, verdict="NOISSUE", round=1)
    _reemit(store, target, handle, content="a rewrite the critic rejected")
    _judge_and_close(store, target, handle, verdict="SERIOUS", round=2)
    assert not _approved(store, node_id)

    _reemit(store, target, handle, content="I(s) at one loop")
    assert not _approved(store, node_id)


def test_a_dependency_edit_lapses_the_dependents_approval(project_root: Path) -> None:
    """One level: a review pass covers the node's own content and the soundness
    of its *declared* dependencies, so an edit to one of those reopens it."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _reemit(store, target, "draft:UPSTREAM", label_stem="upstream", content="U at LO")
    _reemit(store, target, handle, dependencies=["draft:UPSTREAM"])
    _judge_and_close(store, target, handle)
    assert _approved(store, node_id)

    _reemit(store, target, "draft:UPSTREAM", label_stem="upstream", content="U at NLO")
    assert not _approved(store, node_id)


def test_an_edit_two_levels_up_does_not_lapse_it(project_root: Path) -> None:
    """Transitivity is the gate's, not the hash's. With X -> Y -> Q, an edit to X
    lapses Y; the target cannot complete until Y is re-judged, and only if Y then
    changes does Q lapse."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _reemit(store, target, "draft:X", label_stem="x", content="X at LO")
    _reemit(store, target, "draft:Y", label_stem="y", content="Y from X",
            dependencies=["draft:X"])
    _reemit(store, target, handle, dependencies=["draft:Y"])
    _judge_and_close(store, target, handle)
    assert _approved(store, node_id)

    _reemit(store, target, "draft:X", label_stem="x", content="X at NLO")
    assert _approved(store, node_id)


def test_resolved_hash_is_unmoved_by_a_dependency_edit(project_root: Path) -> None:
    """The Stage watermark is the *unchained* hash: a Stage's narrative describes
    its own products, not their upstream."""
    store = ensure_project(project_root)
    node_fields = {
        "description": "curated",
        "content": "I(s) = 1",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    store.store_node(label="UPSTREAM", actor="human", **node_fields)
    target, handle, _ = _seed(store)
    _judge_and_close(store, target, handle)
    store.store_node(
        label="PROMOTED",
        draft_handle=handle,
        actor="human",
        override_review=True,
        dependencies=["UPSTREAM"],
        **node_fields,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    assert store.stage_staleness()[handle]["stale"] is False

    store.store_node(
        label="UPSTREAM", content="upstream moved on", actor="human", may_update=True
    )
    assert store.stage_staleness()[handle]["stale"] is False


def test_the_queue_flag_agrees_with_the_gate_after_an_edit(project_root: Path) -> None:
    """``latest_closed_judgments`` reads through the same private helper the
    curation gate runs, so the queue's ``[APPROVED]`` tag and the gate cannot
    disagree. The lapsed row stays visible — it carries the feedback the author
    acts on — and reads as not counting."""
    store = ensure_project(project_root)
    target, handle, node_id = _seed(store)
    _judge_and_close(store, target, handle)
    (row,) = store.latest_closed_judgments([handle], verdict_threshold=THRESHOLD)[handle]
    assert (row["approved"], row["counts"]) == (True, True)

    _reemit(store, target, handle, content="I(s) corrected at one loop")
    (row,) = store.latest_closed_judgments([handle], verdict_threshold=THRESHOLD)[handle]
    assert (row["approved"], row["counts"]) == (False, False)
    assert row["approved"] is _approved(store, node_id)
