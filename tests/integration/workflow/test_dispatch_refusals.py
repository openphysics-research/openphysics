"""Refusals, reservations and writes through a revision's dispatch decision."""
import json

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools, graph_tools, workflow_tools
from openphysics.store.product_judgments import Product
from tests.integration.workflow.test_revision_review_loop import Loop, loop
from tests.unit.sharing.install_lab import Share


def items(loop):
    return [i for i in loop.b.get_attention()["items"] if i["type"] == "loop_dispatch"]


@pytest.mark.parametrize(("opened", "requested", "number"), [
    ("calculator", "calculator-critic", 0), ("calculator-critic", "calculator", 1),
    ("calculator", "calculator", 1), ("calculator", "analyst", 2),
])
def test_an_occupied_slot_names_the_brief_to_reuse(loop, opened, requested, number):
    loop.staff("calculator", "analyst")
    active = loop.brief(opened, 0)
    answer = loop.write(requested, number)
    assert active["id"] in answer and "fresh subagent" in answer
    assert items(loop) == []
    assert not loop.b.store.brief_is_abandoned(active["id"])


@pytest.mark.parametrize("due", ["author", "critic"])
def test_the_wrong_side_names_the_due_key_without_a_request(loop, due):
    loop.staff("calculator")
    loop.close(loop.brief("calculator", 0))
    key = "calculator-critic"
    if due == "author":
        critic = loop.brief(key, 0)
        loop.judge(critic, "FATAL")
        loop.close(critic)
        key = "calculator"
    proposed = loop.row()["next_dispatch"]
    answer = loop.write("calculator" if due == "critic" else "calculator-critic", 1)
    assert f"awaits the {due} ({key})" in answer
    assert items(loop) == []
    assert loop.row()["next_dispatch"] == proposed


def test_a_pending_change_leaves_the_legal_critic_in_the_row(loop):
    loop.staff("calculator", "writer")
    loop.close(loop.brief("calculator", 0))
    before = loop.row()
    assert "another Critic" in loop.write("writer-critic", 1)
    after = loop.row()
    assert after["dispatch_action"]["requests"]["writer-critic"] == loop.request("writer-critic")["refusal_id"]
    for field in ("next_dispatch", "awaiting", "next_round"):
        assert after[field] == before[field]
    assert loop.b._target_loop_continues(loop.tid)


def test_an_approved_inflight_revision_has_no_dispatch_to_bless(loop):
    loop.staff("calculator", "writer")
    loop.close(loop.brief("calculator", 0))
    critic = loop.brief("calculator-critic", 0)
    loop.judge(critic, "NOISSUE")
    loop.close(critic)
    assert loop.row()["state"] == "inflight"
    assert "nothing left to dispatch" in loop.write("writer", 1)
    assert not items(loop)
    loop.b.complete_target(loop.tid, actor="human", reason="Done")
    assert "Resume the target" in loop.write("writer", 1)
    assert not items(loop)


def test_blessing_names_its_retirements_and_the_idless_binding(loop):
    loop.staff("calculator", "coder", "analyst")
    analyst = loop.brief("analyst", None)
    calc = loop.brief("calculator", 0, read=False)
    comm_tools.get_brief(loop.b, brief_id=calc["id"])
    assert "A person can allow" in loop.write("coder", 1)
    item, = items(loop)
    assert item["meta"]["retires"] == [calc["id"]]
    assert calc["id"] in item["body"]
    loop.b.bless_dispatch(loop.tid, refusal_id=item["meta"]["refusal_id"])
    answer = loop.write("coder", 1)
    assert "Brief written:" in answer and "/sessions/reap-binding" in answer
    assert not loop.b.store.brief_is_abandoned(analyst["id"])
    assert loop.b.store.get_communication(calc["id"])["payload"]["abandon_reason"] == "A blessed dispatch replaced this brief."


def fork(tmp_path):
    share = Share(tmp_path)
    left, right = share.workspace("left"), share.workspace("right")
    a = Loop(left)
    share.pull(right, share.push(left))
    return share, a, Loop(right, a.tid)


@pytest.fixture
def changing_retirements(tmp_path):
    share, a, b = fork(tmp_path)
    key = "writer-critic"
    peers = []
    for branch in (a, b):
        branch.staff("writer")
        peers.append(branch.brief(key, 0, read=False)["id"])
    share.pull(a.b.store, share.push(b.b.store))
    store = a.b.store
    store.upsert_communication(
        kind="brief", target_id=a.tid, revision=0, round=0, role_set="calculator",
        payload={"abandoned_at": "2026-01-01", "read_before_abandonment": True},
    )
    retained_key = "retained-role"
    retained = store.upsert_communication(
        kind="report", target_id=a.tid, revision=0, round=1,
        role_set=retained_key, payload={"summary": "Retained report"},
    )
    assert "A person can allow" in a.write(key, 0)
    request = a.request(key)
    assert request["retires"] == [max(peers)]

    def qualify_report():
        # A judgment qualifies the retained report for the round floor without
        # changing the brief or report rows used in the refusal's history.
        store.judge_product(
            product_kind="target_completion", product_ref=a.tid,
            hash=store.live_product_hash(Product(kind="target_completion", ref=a.tid)),
            critic_role_set=retained_key, verdict="FATAL", feedback="Further work needed",
            round=1, revision=0, target_id=a.tid, report_id=retained["id"],
        )

    return a, key, sorted(peers), request, qualify_report


def test_changed_retirements_expire_the_request_before_blessing(changing_retirements):
    a, _, peers, request, qualify_report = changing_retirements
    qualify_report()
    with pytest.raises(ValidationError, match="This dispatch request has expired."):
        a.b.bless_dispatch(a.tid, refusal_id=request["refusal_id"])
    with a.b.store.read_transaction() as conn:
        assert not a.b.store.has_dispatch_blessing(conn, a.tid, request["refusal_id"])
    assert not items(a)
    assert all(not a.b.store.brief_is_abandoned(brief_id) for brief_id in peers)


def test_changed_retirements_require_a_new_blessing_before_the_brief_write(changing_retirements):
    a, key, peers, request, qualify_report = changing_retirements
    a.b.bless_dispatch(a.tid, refusal_id=request["refusal_id"])
    qualify_report()

    assert "A person can allow" in a.write(key, 2)
    assert all(not a.b.store.brief_is_abandoned(brief_id) for brief_id in peers)
    replacement = a.request(key)
    assert replacement["refusal_id"] != request["refusal_id"]
    assert replacement["retires"] == peers
    with pytest.raises(ValidationError, match="expired"):
        a.b.bless_dispatch(a.tid, refusal_id=request["refusal_id"])
    a.b.bless_dispatch(a.tid, refusal_id=replacement["refusal_id"])
    assert "Brief written:" in a.write(key, 2)
    assert all(a.b.store.brief_is_abandoned(brief_id) for brief_id in peers)


def test_a_request_records_the_retirement_list_and_explains_the_loop_change(loop):
    loop.staff("calculator", "coder")
    brief = loop.brief("calculator", 0)
    assert "A person can allow" in loop.write("coder", 1)
    item, = items(loop)
    request = loop.b.store.get_state_value(f"loop_dispatch.{loop.tid}")["coder"]
    assert request["retires"] == item["meta"]["retires"] == [brief["id"]]
    assert item["title"] == "Allow a change to the review loop on Review the result?"
    assert item["body"] == (
        "Change the review loop on revision 0 by allowing a dispatch to 'coder'? "
        f"If the brief for this dispatch is written, it will retire {brief['id']}."
    )


@pytest.mark.parametrize("read", [False, True])
def test_one_blessed_survivor_of_a_pulled_duplicate_slot(tmp_path, read):
    share, a, b = fork(tmp_path)
    peers = []
    for branch in (a, b):
        branch.staff("writer")
        peers.append(branch.brief("writer", 0, read=read)["id"])
    share.pull(a.b.store, share.push(b.b.store))
    assert "A person can allow" in a.write("writer", 0)
    a.b.bless_dispatch(a.tid, refusal_id=a.request("writer")["refusal_id"])
    assert min(peers) in a.write("writer", 0)
    assert [b["id"] for b in a.b.store.open_revision_briefs(target_id=a.tid)] == [min(peers)]
    assert a.row()["dispatch_action"]["state"] == "open"


def test_contested_histories_do_not_require_a_curator_blessing(tmp_path):
    share, a, b = fork(tmp_path)
    for branch, role in [(a, "writer"), (b, "coder")]:
        branch.staff(role)
        branch.close(branch.brief(role, 0))
    share.pull(a.b.store, share.push(b.b.store))
    a.staff("writer", "curator")
    a.b.complete_target(a.tid, actor="human", reason="By hand")
    assert "Brief written:" in a.write("curator", 0)
    assert not items(a)


def test_blessed_authority_continues_through_a_batch_and_deletion(loop, monkeypatch):
    loop.staff("calculator", "coder")
    loop.b.set_config(values={"workflow.max_rounds": 0}, actor="human")
    work = [{"label_stem": f"result{i}", "content": "first", "description": "Work"} for i in range(3)]
    def emit(brief, value):
        return graph_tools.graph_store_prenodes_batch(loop.b, prenodes=[dict(w, content=value) for w in work],
                                                      subagent_session_id=brief["id"])
    first = loop.brief("calculator", 0)
    assert "rejected" not in emit(first, "one")
    loop.close(first)
    takeover = loop.bless("coder", 1)
    assert "rejected" not in emit(takeover, "two")
    loop.close(takeover)
    loop.staff("coder--writer")
    successor = loop.brief("coder--writer", 2)
    reads = []
    history = loop.b._review_history
    def counted(*args, **kwargs):
        reads.append(args[1]["id"])
        return history(*args, **kwargs)
    monkeypatch.setattr(loop.b, "_review_history", counted)
    assert "rejected" not in emit(successor, "three")
    assert reads == [loop.tid]
    assert "Deleted" in graph_tools.graph_delete_prenode(loop.b, label="draft:RESULT0", subagent_session_id=successor["id"])
    with loop.b.store.read_transaction() as conn:
        assert {json.loads(r[0])["id"] for r in conn.execute("SELECT new_value FROM change_log WHERE field='origin_brief'")} == {first["id"]}


def test_a_human_prenode_can_be_abandoned_before_adoption(loop):
    loop.staff("calculator")
    author = loop.brief("calculator", 0)
    loop.b.store.store_prenode(target=loop.tid, label_stem="human", description="Idea", content="x", actor="human")
    assert "Deleted" in graph_tools.graph_delete_prenode(loop.b, label="draft:HUMAN", subagent_session_id=author["id"])


@pytest.mark.parametrize(("role", "expected"), [("calculator", 0), ("calculator--coder", 1)])
def test_the_critic_writes_at_the_round_the_row_names(loop, role, expected):
    loop.staff("calculator")
    loop.close(loop.brief("calculator", 0))
    loop.staff(role)
    proposal = loop.row()["next_dispatch"]
    key = proposal["role_set"]
    assert proposal["round"] == expected
    assert f"at round {expected}" in loop.write(key, 5)
    assert not items(loop)
    assert "Brief written:" in loop.write(key, expected)


def test_opposite_pulls_choose_the_same_closing_report(tmp_path):
    share, a, b = fork(tmp_path)
    for branch in (a, b):
        branch.staff("writer")
        branch.b.set_config(values={"workflow.max_rounds": 0}, actor="human")
    a.close(a.brief("writer", 0))
    latest = a.close(a.brief("writer", 1))
    other = b.brief("writer", 0)
    b.b.store.upsert_communication(kind="report", role_set="writer", target_id=b.tid,
                                   revision=0, round=0, brief_id=other["id"], payload={"blocked": True})
    left, right = share.push(a.b.store), share.push(b.b.store)
    for branch, incoming in ((a, right), (b, left)):
        share.pull(branch.b.store, incoming)
        branch.b.store.set_target_active(branch.tid, active=True)
        assert branch.b._closing_report(branch.tid, None)["id"] == latest
        row = branch.row()
        assert not row["blocked"] and row["next_dispatch"] == {"role_set": "writer", "round": 2}


@pytest.mark.parametrize(("write", "kwargs"), [
    (graph_tools.graph_mark_draft_resolved, {"draft_handle": "draft:IDEA", "resolution_state": "abandoned", "note": "Discarded"}),
    (graph_tools.graph_store_node, {"label": "WORK", "may_update": True, "content": "changed"}),
    (graph_tools.graph_store_nodes_batch, {"nodes": [{"label": "WORK", "may_update": True, "content": "changed"}]}),
    (graph_tools.graph_delete_node, {"label": "WORK"}),
    (graph_tools.graph_judge_node, {"label": "WORK", "verdict": "FATAL", "feedback": "Wrong"}),
    (graph_tools.graph_flag_node, {"label": "WORK", "verdict": "FATAL", "feedback": "Wrong"}),
    (graph_tools.graph_unflag_node, {"label": "WORK"}),
    (graph_tools.graph_propose_node_edit, {"label": "WORK", "content": "x", "rationale": "Repair"}),
    (workflow_tools.workflow_record_papercut, {"note": "Work"}),
], ids=lambda arg: getattr(arg, "__name__", None))
def test_retirement_between_binding_lookup_and_mutation_refuses_each_writer(loop, monkeypatch, write, kwargs):
    loop.staff("curator")
    brief = loop.brief("curator", 0)
    store = loop.b.store
    subject = store.target_create(label="Independent subject")["id"]
    store.store_node(label="WORK", target=subject, description="Work", content="old",
                     variables_introduced=[], variables_used=[], assumptions=[], actor="human")
    store.store_prenode(target=subject, label_stem="idea", description="Idea", content="x", actor="human")
    if write is graph_tools.graph_unflag_node:
        loop.b.set_config(values={"workflow.auto_flag_clearing": True}, actor="human")
        store.flag_node(label="WORK", flagged=True, reason="Review", actor="human")
        comm_tools.get_brief(loop.b, brief_id=brief["id"])
        loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Failed launch")
        assert "This brief was abandoned" in write(loop.b, **kwargs)
        return
    lookup = loop.b.resolve_active_brief
    def retire(session):
        binding = lookup(session)
        loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Failed launch")
        return binding
    monkeypatch.setattr(loop.b, "resolve_active_brief", retire)
    assert "This brief was abandoned" in write(loop.b, subagent_session_id=brief["id"], **kwargs)


def test_guard_a_live_curator_can_finalize_a_stage(loop):
    loop.staff("curator")
    brief = loop.brief("curator", 0)
    loop.b.store.store_prenode(target=loop.tid, label_stem="work", description="Work", content="x", actor="human")
    answer = graph_tools.graph_mark_draft_resolved(loop.b, draft_handle="draft:WORK", resolution_state="abandoned", note="Work discarded", subagent_session_id=brief["id"])
    assert "rejected" not in answer, answer


@pytest.mark.parametrize("field", ["abandoned_at", "abandon_reason", "abandoned_by", "loop_blessing", "read_before_abandonment", "resolved_success_criteria", "resolved_failure_modes"])
def test_a_null_lifecycle_key_is_still_backend_filled(loop, field):
    loop.staff("writer")
    answer = comm_tools.write_brief(loop.b, role_set="writer", target_label=loop.label, round=0,
                                  payload={"success_criteria": [], "failure_modes": [], field: None})
    assert "rejected" in answer and field in answer


@pytest.mark.parametrize("mark", [{"id": "x", "supersedes": None}, {"id": 5, "supersedes": [{}]}, {"supersedes": ["self"]}])
def test_malformed_blessings_have_no_effect_on_either_workspace(tmp_path, mark):
    share, a, b = fork(tmp_path)
    a.staff("writer", "calculator")
    brief = a.brief("writer", 0)
    a.close(brief)
    if mark.get("supersedes") == ["self"]:
        mark = {"supersedes": [brief["id"]]}
    with a.b.store.atomic_write_batch() as conn:
        a.b.store._merge_payload_in_conn(conn, brief["id"], lambda payload: payload.update(loop_blessing=mark), actor="system")
    share.pull(b.b.store, share.push(a.b.store))
    b.staff("writer", "calculator")
    for branch in (a, b):
        branch.b.store.set_target_active(branch.tid, active=True)
        assert branch.row()["dispatch_action"]["core"] == ["writer"]
        assert "A person can allow" in branch.write("calculator", 1)


def test_deletion_removes_the_local_dispatch_record(loop):
    loop.staff("writer", "calculator")
    loop.close(loop.brief("writer", 0))
    loop.write("calculator", 1)
    assert loop.request("calculator")
    loop.b.store.target_delete(loop.tid)
    assert not loop.b.store.loop_request_targets()


def test_unknown_and_expired_dispatch_requests_are_distinct(loop):
    loop.staff("writer", "calculator")
    loop.close(loop.brief("writer", 0))
    loop.write("calculator", 1)
    rid = loop.request("calculator")["refusal_id"]
    loop.brief("writer-critic", 0)
    with pytest.raises(ValidationError, match="expired"):
        loop.b.bless_dispatch(loop.tid, refusal_id=rid)
    with pytest.raises(ValidationError, match="unknown"):
        loop.b.bless_dispatch(loop.tid, refusal_id="invented")


@pytest.mark.parametrize("operation", ["edit", "revert"])
def test_a_foreign_analyst_is_context_for_edit_and_revert(loop, operation):
    loop.staff("writer")
    store = loop.b.store
    analyst = store.upsert_communication(kind="brief", target_id=loop.tid, revision=0, round=None,
                                         role_set="analyst--cartographer", payload={})
    store.upsert_communication(kind="report", target_id=loop.tid, revision=0, round=None,
                               role_set=analyst["role_set"], brief_id=analyst["id"], payload={})
    if operation == "edit":
        loop.b.target_update(loop.tid, actor="human", deliverables=["Updated"])
        assert store.target_get(loop.tid)["revision"] == 0
    else:
        author = loop.brief("writer", 0)
        loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Failed")
        assert store.brief_is_abandoned(author["id"])


def test_a_known_review_component_in_a_foreign_key_sets_the_numeric_floor(loop):
    loop.staff("writer")
    loop.b.store.upsert_communication(kind="report", role_set="writer--unknown", target_id=loop.tid,
                                      revision=0, round=7, payload={"summary": "Result"})
    assert loop.row()["next_round"] == 8
    assert "at round 8" in loop.write("writer", 0)
    assert "Brief written:" in loop.write("writer", 8)


def test_a_recomposed_author_reads_the_history_once_for_a_batch(loop, monkeypatch):
    loop.staff("calculator")
    loop.b.set_config(values={"workflow.max_rounds": 0}, actor="human")
    author = loop.brief("calculator", 0)
    work = [{"label_stem": f"stage{i}", "description": "Work", "content": "x"} for i in range(3)]
    def emit(brief):
        return graph_tools.graph_store_prenodes_batch(loop.b, prenodes=work, subagent_session_id=brief["id"])
    assert "rejected" not in emit(author)
    loop.close(author)
    loop.staff("calculator--coder")
    successor = loop.brief("calculator--coder", 1)
    original = loop.b._review_history
    reads = []
    def count(conn, target, **kwargs):
        reads.append(target["id"])
        return original(conn, target, **kwargs)
    monkeypatch.setattr(loop.b, "_review_history", count)
    assert "rejected" not in emit(successor)
    assert reads == [loop.tid]


def test_an_old_wrong_side_request_cannot_be_approved(loop):
    loop.staff("calculator")
    loop.close(loop.brief("calculator", 0))
    with loop.b.store.read_transaction() as conn:
        target = loop.b.store.target_get(loop.tid, conn=conn)
        history = loop.b._review_history(conn, target, dispatch=True).fingerprint
    loop.b.store.set_loop_request(loop.tid, {"calculator": {
        "id": "old", "revision": 0, "side": "author", "history": history, "status": "requested",
        "role_set": "calculator", "core": ["calculator"], "created_at": "2026-01-01",
    }})
    with pytest.raises(ValidationError, match="expired"):
        loop.b.bless_dispatch(loop.tid, refusal_id="old")
    assert items(loop) == []


def test_a_pulled_null_or_nested_marker_agrees_with_the_python_reader(loop):
    loop.staff("writer")
    for number, payload in enumerate([{"abandoned_at": None}, {"note": {"abandoned_at": "old"}}]):
        brief = loop.b.store.upsert_communication(kind="brief", role_set="writer", round=number,
                                                   target_id=loop.tid, revision=0, payload=payload)
        assert not loop.b.store.brief_is_abandoned(brief["id"])
        assert brief["id"] in {b["id"] for b in loop.b.store.open_revision_briefs(target_id=loop.tid)}


def test_two_answers_to_one_brief_choose_the_same_report_after_opposite_pulls(tmp_path):
    share = Share(tmp_path)
    left, right = share.workspace("left"), share.workspace("right")
    a = Loop(left)
    a.staff("writer")
    brief = a.brief("writer", 0)
    share.pull(right, share.push(left))
    ids = []
    for store, rid in ((left, "report-a"), (right, "report-z")):
        report = store.upsert_communication(kind="report", role_set="writer", target_id=a.tid,
                                            revision=0, round=0, brief_id=brief["id"],
                                            communication_id=rid, payload={"summary": rid})
        ids.append((report["created_at"], rid))
    cp_left, cp_right = share.push(left), share.push(right)
    latest = max(ids)[1]
    for store, cp in ((left, cp_right), (right, cp_left)):
        share.pull(store, cp)
        assert store.report_for_brief(brief["id"])["id"] == latest
        rewritten = store.upsert_communication(kind="report", role_set="writer", target_id=a.tid,
                                                revision=0, round=0, brief_id=brief["id"],
                                                payload={"summary": "Updated"})
        assert rewritten["id"] == latest


def test_a_choice_of_blessed_keys_names_each_keys_round(tmp_path):
    share, a, b = fork(tmp_path)
    for branch in (a, b):
        branch.staff("writer")
        branch.brief("writer", 0)
    share.pull(a.b.store, share.push(b.b.store))
    a.staff("writer", "calculator")
    for key in ("writer", "calculator"):
        assert "A person can allow" in a.write(key, 0)
        a.b.bless_dispatch(a.tid, refusal_id=a.request(key)["refusal_id"])
    row = a.row()["dispatch_action"]
    assert row["rounds"] == {"writer": 0, "calculator": 1}
    assert row["state"] == "choose" and row["round"] is None
    assert "Brief written:" in a.write("writer", 0)
