"""Unit tests for the node-edit proposal vestibule: propose (ungated), the
listing's live-diff shape and staleness, accept through the human edit path
(cascade and all), the husk arm that no ordinary write path can reach, and the
`change_log` spine both dispositions leave behind."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import ensure_project


def _node(store, label: str, **overrides) -> None:
    payload = {
        "description": "d",
        "content": "c",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    payload.update(overrides)
    store.store_node(label=label, actor="human", **payload)


def _prenode(store, stem: str = "HUSK") -> str:
    store.store_prenode(label_stem=stem, description="draft d", content="draft c")
    return store._normalize_draft_handle(stem)


def _change_rows(store, **filters) -> list[dict]:
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute("SELECT * FROM change_log ORDER BY id")]
    return [
        row
        for row in rows
        if all(row[key] == value for key, value in filters.items())
    ]


def _updated_at(store, label: str) -> str:
    with sqlite3.connect(store.paths.db_path) as conn:
        return conn.execute(
            "SELECT updated_at FROM nodes WHERE label = ?", (label,)
        ).fetchone()[0]


def _proposal_count(store) -> int:
    with sqlite3.connect(store.paths.db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM node_edit_proposals").fetchone()[0]


# --- propose ---------------------------------------------------------------


def test_propose_on_a_stable_node_writes_nothing_to_the_subject(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A", content="original")

    result = store.propose_node_edit(
        label="A", content="corrected", rationale="sign flip in the second term"
    )

    assert result["subject_kind"] == "node"
    assert result["subject"] == "A"
    assert result["proposed_fields"] == ["content"]
    assert result["proposer"] == "agent"
    # The subject is untouched: proposing is not a write to it.
    assert store.get_node("A").node.content == "original"
    assert store.get_node("A").node.flagged is False


def test_propose_mints_a_travel_identity(project_root: Path) -> None:
    """A pending proposal is published research state — the receiving side has
    to be able to name the same proposal — so the row carries a `prop-` uid
    (data-model.md §Physical Column Conventions)."""
    store = ensure_project(project_root)
    _node(store, "A")
    _node(store, "B")

    store.propose_node_edit(label="A", content="one", rationale="r")
    store.propose_node_edit(label="B", content="two", rationale="r")

    with sqlite3.connect(store.paths.db_path) as conn:
        uids = [
            row[0]
            for row in conn.execute("SELECT uid FROM node_edit_proposals").fetchall()
        ]
    assert len(uids) == 2
    assert all(uid.startswith("prop-") for uid in uids)
    assert len(set(uids)) == 2


def test_propose_is_ungated_on_a_verified_unflagged_node(project_root: Path) -> None:
    """The whole point of the vestibule: no flag, no edit permission, no severity
    inflation buys the agent the right to *ask*."""
    store = ensure_project(project_root)
    _node(store, "A")
    store.judge_node(label="A", verdict="NOISSUE", feedback="checks out")
    assert store.get_node("A").node.status == "verified"

    store.propose_node_edit(label="A", content="better", rationale="tighter bound")

    assert store.get_node("A").node.status == "verified"
    assert store.get_node("A").node.flagged is False


def test_propose_on_a_prenode_husk_resolves_the_draft_handle(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    handle = _prenode(store)

    result = store.propose_node_edit(
        label=handle, content="draft c fixed", rationale="typo"
    )

    assert result["subject_kind"] == "prenode"
    assert result["subject"] == handle
    assert result["subject_label_snapshot"] == handle


def test_propose_names_the_missing_subject(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError, match="NOPE"):
        store.propose_node_edit(label="nope", content="x", rationale="r")


def test_propose_requires_at_least_one_field(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    with pytest.raises(ValidationError, match="at least one"):
        store.propose_node_edit(label="A", rationale="r")


@pytest.mark.parametrize(
    "field, value",
    [
        ("dependencies", ["A"]),
        ("variables_introduced", ["x"]),
        ("variables_used", ["x"]),
        ("assumptions", ["a"]),
    ],
)
def test_a_prenode_subject_refuses_stable_only_fields(
    project_root: Path, field: str, value: list[str]
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    handle = _prenode(store)
    with pytest.raises(ValidationError, match="content and description only"):
        store.propose_node_edit(label=handle, rationale="r", **{field: value})
    assert _proposal_count(store) == 0


def test_prenode_content_and_description_are_accepted(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _prenode(store)
    result = store.propose_node_edit(
        label=handle, content="x", description="y", rationale="r"
    )
    assert result["proposed_fields"] == ["content", "description"]


def test_dependencies_are_validated_at_propose_time(project_root: Path) -> None:
    """Fail cheap at propose, not at the user's accept."""
    store = ensure_project(project_root)
    _node(store, "A")
    with pytest.raises(NotFoundError, match="GHOST"):
        store.propose_node_edit(label="A", dependencies=["ghost"], rationale="r")
    assert _proposal_count(store) == 0


def test_stable_content_tex_is_validated_at_propose_time(project_root: Path) -> None:
    """An unbalanced brace fails the agent's propose, never the user's accept."""
    store = ensure_project(project_root)
    _node(store, "A")
    with pytest.raises(ValidationError, match="invalid TeX"):
        store.propose_node_edit(
            label="A", content="See $\\frac{1}{2$ here.", rationale="r"
        )
    assert _proposal_count(store) == 0
    # The husk arm stays permissive: no prenode write path TeX-validates.
    handle = _prenode(store)
    store.propose_node_edit(label=handle, content="sketch $\\frac{1}{2$", rationale="r")
    assert _proposal_count(store) == 1


def test_a_resupplied_unchanged_dependency_set_is_not_a_change(
    project_root: Path,
) -> None:
    """Dependencies are an order-free edge set read back alphabetically; a
    proposal resupplying the same set in caller order must diff as unchanged,
    and accepting it must not demote or flag the verified subject."""
    store = ensure_project(project_root)
    _node(store, "APPLE")
    _node(store, "ZEBRA")
    _node(store, "SUBJ", dependencies=["ZEBRA", "APPLE"])

    store.propose_node_edit(
        label="SUBJ",
        dependencies=["ZEBRA", "APPLE"],
        rationale="dependencies unchanged, caller order",
    )
    entry = store.list_node_edit_proposals()[0]
    # The diff panel must show no change for the unchanged set.
    assert entry["proposed"]["dependencies"] == entry["current"]["dependencies"]

    for label in ("APPLE", "ZEBRA", "SUBJ"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checks out")
    assert store.get_node("SUBJ").node.status == "verified"

    # The subject moved (review stamp does not touch proposable fields), so
    # the accept still applies — and must be a no-op: no update row, no
    # demotion, no flag.
    store.accept_node_edit_proposal(proposal_id=entry["id"])
    node = store.get_node("SUBJ").node
    assert node.status == "verified"
    assert node.flagged is False
    dep_rows = [
        row
        for row in _change_rows(store, operation="update")
        if row["field"] == "dependencies"
    ]
    assert dep_rows == []


def test_proposer_defaults_to_agent_and_records_a_role_set(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    assert store.propose_node_edit(label="A", content="x", rationale="r")[
        "proposer"
    ] == "agent"
    assert store.propose_node_edit(
        label="A", content="y", rationale="r", proposer="calculator"
    )["proposer"] == "calculator"


def test_several_pending_proposals_may_address_one_subject(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    store.propose_node_edit(label="A", content="x", rationale="one")
    store.propose_node_edit(label="A", description="d2", rationale="two")
    assert [row["rationale"] for row in store.list_node_edit_proposals()] == [
        "one",
        "two",
    ]


# --- list ------------------------------------------------------------------


def test_listing_carries_the_live_values_the_proposal_would_replace(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "DEP")
    _node(
        store,
        "A",
        content="original",
        assumptions=["a1"],
        dependencies=["DEP"],
        variables_used=["x"],
    )
    store.propose_node_edit(
        label="A",
        content="corrected",
        assumptions=["a1", "a2"],
        rationale="add the small-angle assumption",
    )

    (entry,) = store.list_node_edit_proposals()

    assert entry["subject_kind"] == "node"
    assert entry["subject"] == "A"
    assert entry["stale"] is False
    assert entry["proposed"] == {"content": "corrected", "assumptions": ["a1", "a2"]}
    # Only the proposed fields, and their live counterparts — the diff panel
    # needs no second read.
    assert entry["current"] == {"content": "original", "assumptions": ["a1"]}


def test_staleness_flips_when_the_subject_moves(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A", content="original")
    store.propose_node_edit(label="A", content="corrected", rationale="r")
    assert store.list_node_edit_proposals()[0]["stale"] is False

    store.store_node(
        label="A", content="the user got there first", actor="human", may_update=True
    )

    assert store.list_node_edit_proposals()[0]["stale"] is True


def test_a_husk_digest_ignores_stable_only_metadata(project_root: Path) -> None:
    """A prenode holds no variables or assumptions, so nothing off its two
    proposable fields can make its proposal stale."""
    store = ensure_project(project_root)
    handle = _prenode(store)
    store.propose_node_edit(label=handle, content="fixed", rationale="r")

    store.store_prenode(label_stem="HUSK", description="draft d", content="draft c")

    assert store.list_node_edit_proposals()[0]["stale"] is False


def test_pending_ids_by_label_covers_stable_nodes_and_prenodes(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    handle = _prenode(store)
    first = store.propose_node_edit(label="A", content="x", rationale="r")["id"]
    second = store.propose_node_edit(label="A", description="d", rationale="r")["id"]
    third = store.propose_node_edit(label=handle, content="y", rationale="r")["id"]

    assert store.pending_proposal_ids_by_label() == {
        "A": [first, second],
        handle: [third],
    }


# --- accept ----------------------------------------------------------------


def test_accept_applies_through_the_human_edit_path_and_fires_the_cascade(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "UP", content="up")
    _node(store, "DOWN", content="down", dependencies=["UP"])
    store.judge_node(label="UP", verdict="NOISSUE", feedback="ok")
    store.judge_node(label="DOWN", verdict="NOISSUE", feedback="ok")
    assert store.get_node("UP").node.status == "verified"
    assert store.get_node("DOWN").node.status == "verified"

    proposal = store.propose_node_edit(
        label="UP", content="up corrected", rationale="sign flip"
    )
    node = store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert node.content == "up corrected"
    # A substantive edit of an unflagged verified node: demoted, review reset,
    # the direct dependent's review reset too, and no flag either end — the
    # ordinary cascade, untouched by the vestibule.
    edited = store.get_node("UP").node
    assert edited.flagged is False
    assert edited.review_state == "unreviewed"
    assert edited.status == "provisional"
    downstream = store.get_node("DOWN").node
    assert downstream.flagged is False
    assert downstream.status == "provisional"
    assert downstream.review_state == "unreviewed"
    # The edit is recorded as the user's, not the proposer's.
    updates = _change_rows(store, operation="update", node_label_snapshot="UP")
    assert [(row["field"], row["actor"]) for row in updates] == [("content", "human")]


def test_accept_refuses_a_locked_subject_and_keeps_the_row(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    store.judge_node(label="A", verdict="NOISSUE", feedback="ok")
    proposal = store.propose_node_edit(label="A", content="edited", rationale="r")
    store.lock_node(label="A")

    with pytest.raises(ConflictError, match="Locked nodes are immutable"):
        store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert store.get_node("A").node.content == "c"
    assert [entry["id"] for entry in store.list_node_edit_proposals()] == [
        proposal["id"]
    ]


def test_accept_refuses_a_stale_proposal_and_writes_nothing(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A", content="original")
    proposal = store.propose_node_edit(label="A", content="proposed", rationale="r")
    store.store_node(
        label="A", content="the user got there first", actor="human", may_update=True
    )

    with pytest.raises(ConflictError, match="re-propose"):
        store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert store.get_node("A").node.content == "the user got there first"
    assert len(store.list_node_edit_proposals()) == 1
    assert not _change_rows(store, operation="accept_edit_proposal")


def test_accept_on_a_husk_writes_the_row_and_advances_updated_at(
    project_root: Path,
) -> None:
    """`store_node` refuses a prenode and `store_prenode` refuses a resolved
    draft, which is precisely the gap the vestibule covers."""
    store = ensure_project(project_root)
    handle = _prenode(store)
    before = _updated_at(store, handle)
    proposal = store.propose_node_edit(
        label=handle,
        content="draft c fixed",
        description="draft d fixed",
        rationale="typo",
    )

    node = store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert node.content == "draft c fixed"
    assert node.description == "draft d fixed"
    assert node.status == "prenode"
    assert _updated_at(store, handle) >= before
    # One update row per changed field, attributed to the user, and no cascade:
    # a husk has no trust cone to stamp.
    updates = _change_rows(store, operation="update", node_label_snapshot=handle)
    assert sorted(row["field"] for row in updates) == ["content", "description"]
    assert {row["actor"] for row in updates} == {"human"}
    assert all(row["cascade_id"] is None for row in updates)
    assert not _change_rows(store, operation="flag")
    assert not _change_rows(store, operation="clear_review_pass")


def test_accept_wipes_the_row_and_logs_the_disposition(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    proposal = store.propose_node_edit(
        label="A", content="edited", rationale="why", proposer="calculator"
    )

    store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert store.list_node_edit_proposals() == []
    assert _proposal_count(store) == 0
    (accepted,) = _change_rows(store, operation="accept_edit_proposal")
    assert accepted["actor"] == "human"
    assert accepted["new_value"] == "why"
    # The proposer attribution survives the wiped row on the audit spine.
    assert accepted["reason"] == "calculator"


def test_accept_names_the_missing_proposal(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError, match="404"):
        store.accept_node_edit_proposal(proposal_id=404)


# --- reject ----------------------------------------------------------------


def test_reject_wipes_the_row_and_logs_the_reason(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A", content="original")
    proposal = store.propose_node_edit(label="A", content="edited", rationale="why")

    result = store.reject_node_edit_proposal(
        proposal_id=proposal["id"], reason="the original is right"
    )

    assert result == {
        "proposal_id": proposal["id"],
        "subject_kind": "node",
        "subject": "A",
        "rejected": True,
    }
    assert store.list_node_edit_proposals() == []
    assert store.get_node("A").node.content == "original"
    (rejected,) = _change_rows(store, operation="reject_edit_proposal")
    assert rejected["actor"] == "human"
    assert rejected["old_value"] == "why"
    assert rejected["reason"] == "the original is right"


def test_reject_reason_is_optional(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    proposal = store.propose_node_edit(label="A", content="edited", rationale="why")

    store.reject_node_edit_proposal(proposal_id=proposal["id"])

    (rejected,) = _change_rows(store, operation="reject_edit_proposal")
    assert rejected["reason"] is None


# --- audit spine and lifecycle --------------------------------------------


def test_the_three_operations_carry_their_actors_and_values(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    accepted = store.propose_node_edit(
        label="A", content="x", rationale="accept me", proposer="coder"
    )
    rejected = store.propose_node_edit(label="A", description="d2", rationale="drop me")

    proposals = _change_rows(store, operation="propose_edit")
    assert [(row["actor"], row["new_value"], row["reason"]) for row in proposals] == [
        ("agent", "accept me", "coder"),
        ("agent", "drop me", "agent"),
    ]
    store.accept_node_edit_proposal(proposal_id=accepted["id"])
    store.reject_node_edit_proposal(proposal_id=rejected["id"], reason="no")
    assert [row["actor"] for row in _change_rows(store, operation="accept_edit_proposal")] == [
        "human"
    ]
    assert [row["actor"] for row in _change_rows(store, operation="reject_edit_proposal")] == [
        "human"
    ]


def test_deleting_the_subject_takes_its_proposals_with_it(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    store.propose_node_edit(label="A", content="x", rationale="r")
    assert _proposal_count(store) == 1

    store.delete_node(label="A")

    assert _proposal_count(store) == 0
    assert store.list_node_edit_proposals() == []


def test_every_write_bumps_the_graph_change_cursor(project_root: Path) -> None:
    """The extension refreshes off the same revision the node write path bumps —
    `_log_change` is what carries it, so all three dispositions do."""
    store = ensure_project(project_root)
    _node(store, "A")

    def revisions() -> tuple[int, int]:
        snapshot = store.get_project_state_revision_snapshot()
        return snapshot["graph"]["revision"], snapshot["changes"]["revision"]

    before = revisions()
    proposal = store.propose_node_edit(label="A", content="x", rationale="r")
    after_propose = revisions()
    assert after_propose > before

    store.accept_node_edit_proposal(proposal_id=proposal["id"])
    assert revisions() > after_propose

    second = store.propose_node_edit(label="A", description="d2", rationale="r")
    after_second = revisions()
    store.reject_node_edit_proposal(proposal_id=second["id"])
    assert revisions() > after_second
