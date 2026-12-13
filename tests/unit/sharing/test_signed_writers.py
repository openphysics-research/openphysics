"""Every store writer whose change a unit family publishes moves its signed key.

A Pull or Move Base preview is valid while its `input_signature` holds, and the
signature reads the revision keys a captured family observes (ruling R15), each
family's writers moving the key sharing.md §"Preview validity" gives it (R30).
Each test here writes once through one store writer and reads the revisions the
signature carries before and after: the family's key moves. The writers
transcript sync drives also rewrite what they read on every pass, and a rewrite
of the values a row already holds moves nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing.capture import input_signature
from openphysics.sharing.families import attribution_delegation, attribution_session
from openphysics.sharing.types import CaptureContext
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store import sessions as store_sessions
from openphysics.store.project_state import GRAPH_FOLD_STATE_KEY

from sharing_lab import goal, node, paper


def _signed(store: OpenPhysicsStore) -> dict[str, Any]:
    """The revisions the preview signature carries."""
    return json.loads(input_signature(store, store.paths, ()))["revisions"]


def _moved_by(store: OpenPhysicsStore, write: Callable[[], Any]) -> set[str]:
    """The signed keys one write moves."""
    before = _signed(store)
    write()
    after = _signed(store)
    return {key for key in after if after[key] != before.get(key)}


@pytest.fixture()
def store(tmp_path: Path) -> OpenPhysicsStore:
    return ensure_project(tmp_path / "workspace")


def _session(store: OpenPhysicsStore, session_id: str = "sess-1", **fields: Any) -> None:
    """A session as transcript sync records it, with its first turn."""
    store.upsert_session_record(
        {
            "session_id": session_id,
            "display_name": "Calculator",
            "session_kind": "subagent",
            "provider": "claude_code",
            "model": "model-a",
            "started_at": "2026-09-27T10:00:00Z",
            **fields,
        }
    )
    store.upsert_turn_records(session_id, [{"turn_id": "turn-1", "turn_index": 0}])


# --- literature -------------------------------------------------------------


def test_registering_a_paper_moves_literature(store: OpenPhysicsStore) -> None:
    moved = _moved_by(store, lambda: paper(store, {"arxiv_id": "2401.00001"}))
    assert moved == {"literature"}


def test_a_paper_update_moves_literature(store: OpenPhysicsStore) -> None:
    paper(store, {"arxiv_id": "2401.00001"})
    moved = _moved_by(
        store,
        lambda: store.update_paper(
            {"arxiv_id": "2401.00001"}, relevance="the main reference", actor="human"
        ),
    )
    assert moved == {"literature"}


def test_merging_duplicate_papers_moves_literature(store: OpenPhysicsStore) -> None:
    paper(store, {"arxiv_id": "2401.00001"})
    paper(store, {"doi": "10.1000/one"})
    moved = _moved_by(
        store,
        lambda: store.upsert_paper_metadata(
            {"arxiv_id": "2401.00001", "doi": "10.1000/one", "title": "A paper"},
            actor="human",
        ),
    )
    assert moved == {"literature"}


def test_a_paper_note_moves_literature(store: OpenPhysicsStore) -> None:
    row = paper(store, {"arxiv_id": "2401.00001"})
    moved = _moved_by(
        store,
        lambda: store.insert_paper_note(
            paper_id=int(row["paper_id"]),
            author_role="digester",
            file_path=f"literature/{row['folder']}/read.md",
        ),
    )
    assert moved == {"literature"}


def test_an_import_build_policy_change_moves_literature(store: OpenPhysicsStore) -> None:
    store.set_onboarded_files(
        [{"path": "openphysics-imports/notes.md", "build_policy": "do_not_build"}]
    )
    rows = store.get_onboarded_files()
    rows[0]["build_policy"] = "buildable"
    assert _moved_by(store, lambda: store.set_onboarded_files(rows)) == {"literature"}
    assert _moved_by(store, lambda: store.set_onboarded_files(rows)) == set()


def test_an_import_transcript_manifest_change_moves_literature(
    store: OpenPhysicsStore,
) -> None:
    entry = {
        "share_url": "https://example.org/share/1",
        "source": "claude_code",
        "title": "A conversation",
        "status": "imported",
        "dir": "openphysics-imports/transcripts/a-conversation",
    }
    assert _moved_by(store, lambda: store.set_onboarded_transcripts([entry])) == {"literature"}


# --- graph ------------------------------------------------------------------


def test_recording_provenance_moves_graph(store: OpenPhysicsStore) -> None:
    node(store, "A", "a", goal(store, "Goal"))
    moved = _moved_by(
        store,
        lambda: store.record_provenance(
            label="A", backend="python", input_text="1+1", output_text="2"
        ),
    )
    assert moved == {"graph"}


def test_passive_provenance_moves_graph_when_it_records_a_row(
    store: OpenPhysicsStore,
) -> None:
    _session(store)
    node(store, "A", "a", goal(store, "Goal"), actor="agent")
    rows = store.list_change_rows_for_attribution(
        windows=[("0000-01-01T00:00:00Z", "9999-12-31T23:59:59Z")]
    )
    store.apply_change_attributions(
        [
            {"change_id": row["change_id"], "status": "certain", "session_id": "sess-1", "turn_id": "turn-1"}
            for row in rows
        ]
    )

    def record() -> int:
        return store.record_passive_provenance(
            session_id="sess-1",
            turn_id="turn-1",
            backend="wolfram",
            input_text="Integrate[x, x]",
            output_text="x^2/2",
        )

    assert _moved_by(store, record) == {"graph"}
    assert _moved_by(store, record) == set()


def test_a_nodes_tags_edit_moves_graph(store: OpenPhysicsStore) -> None:
    node(store, "A", "a", goal(store, "Goal"), tags=["kept"])
    store.judge_node(label="A", verdict="NOISSUE", feedback="stands")
    store.lock_node(label="A")

    moved = _moved_by(store, lambda: store.edit_node_tags(label="A", add=["new"]))

    assert moved == {"graph", "cluster_graph"}
    assert _moved_by(store, lambda: store.edit_node_tags(label="A", add=["new"])) == set()


# --- presentation -----------------------------------------------------------


def test_saving_node_layouts_moves_presentation(store: OpenPhysicsStore) -> None:
    node(store, "A", "a", goal(store, "Goal"))
    moved = _moved_by(
        store, lambda: store.save_node_layouts([{"label": "A", "x": 1.0, "y": 2.0}])
    )
    assert moved == {"presentation"}


def test_the_graph_fold_state_moves_presentation(store: OpenPhysicsStore) -> None:
    fold = {"strands": ["a"]}
    moved = _moved_by(
        store, lambda: store.set_state_value(GRAPH_FOLD_STATE_KEY, fold, source="extension")
    )
    assert moved == {"presentation"}
    assert (
        _moved_by(
            store,
            lambda: store.set_state_value(GRAPH_FOLD_STATE_KEY, fold, source="extension"),
        )
        == set()
    )


def test_a_local_state_value_moves_nothing_signed(store: OpenPhysicsStore) -> None:
    moved = _moved_by(store, lambda: store.set_state_value("wizard.step", 3))
    assert moved == set()


def test_dismissing_and_restoring_an_attention_item_moves_presentation(
    store: OpenPhysicsStore,
) -> None:
    assert _moved_by(store, lambda: store.ack_attention_item("item-1")) == {"presentation"}
    assert "presentation" not in _moved_by(store, lambda: store.ack_attention_item("item-1"))
    assert _moved_by(store, lambda: store.unack_attention_item("item-1")) == {"presentation"}


# --- sessions ---------------------------------------------------------------


def test_transcript_sync_changing_a_session_moves_sessions(
    store: OpenPhysicsStore,
) -> None:
    _session(store)
    assert _moved_by(store, lambda: _session(store, model="model-b")) == {"sessions"}


def test_transcript_sync_rewriting_a_session_unchanged_moves_nothing_signed(
    store: OpenPhysicsStore,
) -> None:
    _session(store)
    assert _moved_by(store, lambda: _session(store)) == set()


def test_a_session_whose_transcript_path_alone_changed_moves_nothing_signed(
    store: OpenPhysicsStore,
) -> None:
    _session(store, transcript_path="/tmp/a.jsonl")
    assert _moved_by(store, lambda: _session(store, transcript_path="/tmp/b.jsonl")) == set()


def _delegation(**fields: Any) -> dict[str, Any]:
    return {
        "delegation_event_id": "del-1",
        "provider": "claude_code",
        "parent_session_id": "sess-1",
        "child_session_id": None,
        "spawn_at": "2026-09-27T10:01:00Z",
        "observed_at": "2026-09-27T10:01:00Z",
        "provider_action": "Agent",
        "inferred_roles": ["calculator"],
        "confidence": "probable",
        **fields,
    }


def test_a_delegation_event_moves_sessions(store: OpenPhysicsStore) -> None:
    _session(store)
    moved = _moved_by(store, lambda: store.upsert_delegation_events([_delegation()]))
    assert moved == {"sessions"}


def test_a_delegation_event_rewritten_unchanged_moves_nothing_signed(
    store: OpenPhysicsStore,
) -> None:
    _session(store)
    store.upsert_delegation_events([_delegation()])
    assert _moved_by(store, lambda: store.upsert_delegation_events([_delegation()])) == set()
    assert _moved_by(
        store,
        lambda: store.upsert_delegation_events([_delegation(child_session_id="sess-2")]),
    ) == {"sessions"}


def test_a_session_kind_change_moves_sessions(store: OpenPhysicsStore) -> None:
    _session(store, session_kind="unknown")
    assert _moved_by(store, lambda: store.update_session_kind("sess-1", "main")) == {"sessions"}
    assert _moved_by(store, lambda: store.update_session_kind("sess-1", "main")) == set()


def test_a_role_attribution_backfill_moves_sessions(store: OpenPhysicsStore) -> None:
    _session(store)

    def backfill() -> int:
        return store.backfill_session_role_attribution(
            lambda staffing: ("calculator", "probable"), session_ids=["sess-1"]
        )

    assert _moved_by(store, backfill) == {"sessions"}
    assert _moved_by(store, backfill) == set()


def test_ending_an_active_brief_binding_moves_sessions(store: OpenPhysicsStore) -> None:
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", payload={"summary": "a brief"}
    )
    store.bind_active_brief(
        session_id="sess-9", brief_id=brief["id"], staffing_snapshot="[]"
    )
    assert _moved_by(store, lambda: store.clear_active_brief(session_id="sess-9")) == {"sessions"}


def test_attributing_a_change_moves_sessions(store: OpenPhysicsStore) -> None:
    _session(store)
    node(store, "A", "a", goal(store, "Goal"), actor="agent")
    rows = store.list_change_rows_for_attribution(
        windows=[("0000-01-01T00:00:00Z", "9999-12-31T23:59:59Z")]
    )
    assert rows
    moved = _moved_by(
        store,
        lambda: store.apply_change_attributions(
            [
                {"change_id": row["change_id"], "status": "certain", "session_id": "sess-1", "turn_id": "turn-1"}
                for row in rows
            ]
        ),
    )
    assert moved == {"sessions"}


# --- briefs -----------------------------------------------------------------


def test_stamping_a_reports_commit_moves_briefs(store: OpenPhysicsStore) -> None:
    report = store.upsert_communication(
        kind="report", role_set="calculator", payload={"summary": "done"}
    )
    moved = _moved_by(store, lambda: store.set_report_git_commit(report["id"], "abc123"))
    assert moved == {"briefs"}


def test_a_briefs_working_directories_move_briefs(store: OpenPhysicsStore) -> None:
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", payload={"summary": "a brief"}
    )
    moved = _moved_by(
        store,
        lambda: store.set_brief_working_directories(
            brief["id"], {"shared_directory": "calculations/goal.1"}
        ),
    )
    assert moved == {"briefs"}


def test_pinning_a_briefs_checklist_moves_briefs(store: OpenPhysicsStore) -> None:
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", payload={"summary": "a brief"}
    )
    moved = _moved_by(
        store,
        lambda: store.set_brief_resolved_checklists(
            brief["id"], success_criteria=["it closes"], failure_modes=["I DID NOT guess"]
        ),
    )
    assert moved == {"briefs"}


def test_closing_a_critic_round_moves_briefs(store: OpenPhysicsStore) -> None:
    target = store.target_create(label="Judged goal")
    draft = store.store_prenode(
        label_stem="loop_integral",
        description="a loop integral",
        content="I(s)",
        target=target["id"],
        revision=target["revision"],
    )
    store.judge_product(
        product_kind="prenode",
        product_ref=draft.draft.draft_handle,
        hash=store.prenode_live_hash(draft.draft.draft_handle),
        critic_role_set="calculator-critic",
        verdict="SERIOUS",
        feedback="a sign error",
        round=1,
        target_id=target["id"],
        revision=target["revision"],
    )
    report = store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target["id"],
        revision=target["revision"],
        round=1,
        payload={"summary": "round closed"},
    )
    moved = _moved_by(
        store,
        lambda: store.close_round_judgments(
            critic_role_set="calculator-critic",
            round=1,
            target_id=target["id"],
            revision=target["revision"],
            report_id=report["id"],
        ),
    )
    assert moved == {"briefs"}


def test_restamping_an_unchanged_payload_moves_nothing(store: OpenPhysicsStore) -> None:
    report = store.upsert_communication(
        kind="report", role_set="calculator", payload={"summary": "done"}
    )
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", payload={"summary": "a brief"}
    )
    store.set_report_git_commit(report["id"], "abc123")
    store.set_brief_working_directories(brief["id"], {"shared_directory": "calculations/g.1"})

    assert _moved_by(store, lambda: store.set_report_git_commit(report["id"], "abc123")) == set()
    assert (
        _moved_by(
            store,
            lambda: store.set_brief_working_directories(
                brief["id"], {"shared_directory": "calculations/g.1"}
            ),
        )
        == set()
    )


# --- foreign-key cascades ---------------------------------------------------


def test_deleting_a_goal_moves_the_revisions_of_what_cited_it(
    store: OpenPhysicsStore,
) -> None:
    """A Goal's brief and a paper note filed under it lose their Goal with it."""
    target = store.target_create(label="Doomed goal", deliverables=["x"], actor="human")
    store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=1,
        payload={"summary": "a brief"},
    )
    row = paper(store, {"arxiv_id": "2401.00001"})
    store.insert_paper_note(
        paper_id=int(row["paper_id"]),
        author_role="digester",
        file_path=f"literature/{row['folder']}/read.md",
        target_id=target["id"],
    )

    moved = _moved_by(store, lambda: store.target_delete(target["id"], actor="human"))

    assert moved == {"targets", "briefs", "literature"}


def test_deleting_a_judged_prenode_moves_briefs(store: OpenPhysicsStore) -> None:
    """The judgment keeps its verdict and loses the node it named; its Goal stays."""
    target = store.target_create(label="Judged goal", deliverables=["x"], actor="human")
    draft = store.store_prenode(
        label_stem="loop_integral",
        description="a loop integral",
        content="I(s)",
        target=target["id"],
        revision=target["revision"],
        actor="human",
    )
    store.judge_product(
        product_kind="prenode",
        product_ref=draft.draft.draft_handle,
        hash=store.prenode_live_hash(draft.draft.draft_handle),
        critic_role_set="calculator-critic",
        verdict="SERIOUS",
        feedback="a sign error",
        round=1,
    )

    moved = _moved_by(
        store, lambda: store.delete_node(label=draft.draft.draft_handle, actor="human")
    )

    assert moved == {"graph", "cluster_graph", "briefs"}


def test_deleting_a_placed_node_moves_presentation(store: OpenPhysicsStore) -> None:
    node(store, "A", "a", goal(store, "Goal"))
    store.save_node_layouts([{"label": "A", "x": 1.0, "y": 2.0}])

    moved = _moved_by(store, lambda: store.delete_node(label="A", actor="human"))

    assert moved == {"graph", "cluster_graph", "presentation"}


# --- what the attribution families publish ------------------------------------


def test_a_delegation_with_no_time_keeps_the_one_it_was_first_stamped_with(
    store: OpenPhysicsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _session(store)
    ticks = iter(range(10**6))
    monkeypatch.setattr(
        store_sessions, "utc_now", lambda: f"2026-09-28T10:00:{next(ticks) % 60:02d}Z"
    )
    store.upsert_delegation_events([_delegation(observed_at=None)])
    stamped = store.list_session_delegations("sess-1")

    assert _moved_by(
        store, lambda: store.upsert_delegation_events([_delegation(observed_at=None)])
    ) == set()
    assert store.list_session_delegations("sess-1") == stamped


def test_a_turn_only_reattribution_moves_no_session(store: OpenPhysicsStore) -> None:
    """The turn is local; the session and status a change row publishes stay."""
    _session(store)
    store.upsert_turn_records("sess-1", [{"turn_id": "turn-2", "turn_index": 1}])
    node(store, "A", "a", goal(store, "Goal"), actor="agent")
    rows = store.list_change_rows_for_attribution(
        windows=[("0000-01-01T00:00:00Z", "9999-12-31T23:59:59Z")]
    )

    def attribute(turn: str) -> int:
        return store.apply_change_attributions(
            [
                {"change_id": row["change_id"], "status": "certain", "session_id": "sess-1", "turn_id": turn}
                for row in rows
            ]
        )

    attribute("turn-1")

    assert "sessions" not in _moved_by(store, lambda: attribute("turn-2"))


@pytest.mark.parametrize(
    ("family", "columns"),
    [
        (attribution_session.FAMILY, store_sessions._PUBLISHED_SESSION_COLUMNS),
        (attribution_delegation.FAMILY, store_sessions._PUBLISHED_DELEGATION_COLUMNS),
    ],
    ids=["attribution_session", "attribution_delegation"],
)
def test_the_owner_compares_the_columns_its_family_publishes(
    store: OpenPhysicsStore, family: Any, columns: tuple[str, ...]
) -> None:
    """The columns `sessions.py` compares are the ones the family carries."""
    _session(store)
    store.upsert_delegation_events([_delegation()])
    context = CaptureContext(store=store, paths=store.paths, scope=())
    unit_id = family.unit_ids(context)[0]

    carried = family.deserialize(family.serialize(context, unit_id))

    assert set(carried) == set(columns)
