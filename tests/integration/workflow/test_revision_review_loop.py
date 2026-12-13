"""One loop per revision through composition, dispatch, fetch, closure and Pull."""
from contextlib import nullcontext
import json

import pytest
from fastapi.testclient import TestClient

from openphysics import cli, cli_targets
from openphysics.daemon import create_app
from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product
from tests.unit.sharing.install_lab import Share


class Loop:
    label = "Review the result"

    def __init__(self, store, tid=None):
        self.b = BackendService(store.paths.root, process="mcp")
        self.tid = tid or store.target_create(
            label=self.label, state="ready", active=True, deliverables=["a result"]
        )["id"]

    def staff(self, *groups):
        staff = [{"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]}]
        for i, group in enumerate(groups):
            staff.append({"uid": f"member-{i}", "slot": "subagent", "enabled": True,
                          "roles": group.split("--")})
        self.b.update_staff_setting(staff)
        self.b.compose_skills()

    def write(self, key, number):
        return comm_tools.write_brief(
            self.b, role_set=key, round=number, target_label=self.label,
            payload={"objective": "Work", "success_criteria": ["Check the result"],
                     "failure_modes": ["DO NOT skip the check"]},
        )

    def brief(self, key, number, read=True):
        result = self.write(key, number)
        assert "Brief written:" in result, result
        brief = next(b for b in self.b.current_target_revision_briefs(self.tid)
                     if (b["role_set"], b["round"]) == (key, number))
        if read:
            comm_tools.get_brief(self.b, brief_id=brief["id"], subagent_session_id=brief["id"])
        return self.b.store.get_communication(brief["id"])

    def report(self, brief):
        return comm_tools.write_report(self.b, subagent_session_id=brief["id"], payload={
            "summary": "Result",
            **{name: [{"text": x, "checked": True} for x in brief["payload"]["resolved_" + name]]
               for name in ("success_criteria", "failure_modes")},
        })

    def close(self, brief):
        result = self.report(brief)
        assert "Report written:" in result, result
        return next(r for r in self.b.current_target_revision_reports(self.tid)
                    if r["brief_id"] == brief["id"])["id"]

    def judge(self, brief, verdict):
        result = comm_tools.judge_target_completion(
            self.b, hash=self.b.store.live_product_hash(Product(kind="target_completion", ref=self.tid)),
            verdict=verdict, feedback="Checked the result", subagent_session_id=brief["id"],
        )
        assert "rejected" not in result, result

    def emit(self, brief, content="x"):
        return graph_tools.graph_store_prenode(
            self.b, label_stem="result", description="Result", content=content,
            subagent_session_id=brief["id"],
        )

    def row(self):
        return self.b._dispatch_state_per_target([])[0]

    def request(self, key):
        return next(item["meta"] for item in self.b.get_attention()["items"]
                    if item["type"] == "loop_dispatch" and item["meta"]["role_set"] == key)

    def bless(self, key, number):
        assert "A person can allow" in self.write(key, number)
        self.b.bless_dispatch(self.tid, refusal_id=self.request(key)["refusal_id"])
        return self.brief(key, number)


@pytest.fixture()
def loop(project_root):
    return Loop(ensure_project(project_root))


def test_human_blessing_is_local_idempotent_and_consumed_in_the_brief_transaction(loop, monkeypatch):
    loop.staff("calculator", "coder", "writer")
    author = loop.brief("calculator", 0)
    loop.close(author)
    critic = loop.brief("calculator-critic", 0)
    loop.judge(critic, "FATAL")
    loop.close(critic)
    assert "A person can allow" in loop.write("coder", 1)
    item = loop.request("coder")
    assert item["core"] == ["calculator"] and item["revision"] == 0
    assert "A person can allow" in loop.write("writer", 1)
    assert loop.request("coder") == item
    client = TestClient(create_app(service=loop.b, auth_token="local"))
    headers = {"Authorization": "Bearer local"}
    route = f"/target/{loop.tid}/bless-dispatch"
    body = {"refusal_id": item["refusal_id"]}
    for extra in ("actor", "role_set", "revision"):
        assert not client.post(route, json={**body, extra: "x"}, headers=headers).json()["ok"]
    assert client.post(route, json=body, headers=headers).json()["ok"]
    monkeypatch.setattr(cli_targets, "daemon_endpoint", lambda _: nullcontext(client))
    def request(endpoint, method, path, *, body, query):
        return endpoint.request(method, path, json=body, params=query, headers=headers).json()
    monkeypatch.setattr(cli_targets, "request", request)
    assert cli.main(["target", "bless-dispatch", loop.tid, item["refusal_id"],
                     "--project-root", str(loop.b.paths.root)]) == 0
    with loop.b.store.read_transaction() as conn:
        rows = list(conn.execute("SELECT actor, author_user, created_at FROM change_log WHERE operation='bless_dispatch'"))
        assert len(rows) == 1 and rows[0][0] == "human" and rows[0][2]
        assert rows[0][1]
    assert "at round 1" in loop.write("coder", 0)
    with monkeypatch.context() as change:
        def fail(**_):
            raise ValidationError("insert failed")
        change.setattr(loop.b.store, "upsert_communication", fail)
        assert "insert failed" in loop.write("coder", 1)
    assert loop.row()["next_dispatch"] == {"role_set": "coder", "round": 1}
    replacement = loop.brief("coder", 1)
    assert author["id"] in replacement["payload"]["loop_blessing"]["supersedes"]
    loop.close(replacement)
    assert "A person can allow" in loop.write("calculator", 2)
    assert loop.request("calculator")["core"] == ["coder"]
    assert not client.post(route, json=body, headers=headers).json()["ok"]


def test_intersection_and_predecessors_follow_all_read_authors(loop):
    loop.b.set_config(values={"workflow.max_rounds": 0}, actor="human")
    loop.staff("calculator--coder")
    initial = loop.brief("calculator--coder", 0)
    first = loop.close(initial)
    loop.staff("coder--writer")
    assert loop.row()["next_dispatch"] == {"role_set": "coder--writer", "round": 1}
    second = loop.brief("coder--writer", 1)
    assert second["payload"]["prior_report_id"] == first
    loop.close(second)
    loop.staff("digester--writer")
    assert "A person can allow" in loop.write("digester--writer", 2)
    assert loop.request("digester--writer")["core"] == ["coder"]


def test_split_leaves_the_choice_open_until_one_author_reads(loop):
    loop.b.set_config(values={"workflow.max_rounds": 0}, actor="human")
    loop.staff("calculator--coder")
    loop.close(loop.brief("calculator--coder", 0))
    loop.staff("calculator", "coder")
    row = loop.row()
    assert row["next_dispatch"] is None
    assert set(row["dispatch_action"]["keys"]) == {"calculator", "coder"}
    assert loop.b._target_loop_continues(loop.tid)
    loop.close(loop.brief("coder", 1))
    assert "A person can allow" in loop.write("calculator", 2)


def test_predecessor_read_resolves_a_staffed_critic_before_its_first_brief(loop):
    loop.staff("calculator")
    first = loop.close(loop.brief("calculator", 0))
    loop.staff("calculator--coder", "writer")
    assert loop.b.resolve_author_report_id("calculator-critic--coder-critic", loop.tid) == first
    assert loop.b.resolve_author_report_id("writer-critic", loop.tid) is None


def test_recomposed_critic_round_grants_and_prenode_rework(loop):
    loop.staff("calculator--writer")
    original = loop.brief("calculator--writer", 0)
    assert "Stored" in loop.emit(original)
    first = loop.close(original)
    loop.staff("writer")
    action = loop.row()["dispatch_action"]
    assert (action["state"], action["required_tool"]) == ("restaff", "comm.judge_prenode")
    assert "Restaff" in loop.write("writer-critic", 1)
    loop.staff("calculator")
    row = loop.row()
    assert row["next_dispatch"] == {"role_set": "calculator-critic", "round": 1}
    assert row["dispatch_action"]["predecessors"] == {"calculator-critic": {"author_report_id": first}}
    assert "at round 1" in loop.write("calculator-critic", 0)
    critic = loop.brief("calculator-critic", 1)
    assert critic["payload"]["author_report_id"] == first
    comm_tools.judge_prenode(loop.b, label="draft:RESULT", hash=loop.b.store.prenode_live_hash("draft:RESULT"),
                             verdict="SERIOUS", feedback="Rework", subagent_session_id=critic["id"])
    loop.judge(critic, "SERIOUS")
    reviewed = loop.close(critic)
    loop.staff("writer")
    assert loop.row()["dispatch_action"]["required_tool"] == "graph.store_prenode"
    assert "an author that can use graph.store_prenode" in loop.write("writer", 2)
    loop.staff("calculator")
    assert loop.row()["next_dispatch"] == {"role_set": "calculator", "round": 2}
    revised = loop.brief("calculator", 2)
    assert revised["payload"]["critic_report_id"] == reviewed
    assert "rejected" not in loop.emit(revised, "y")
    result = graph_tools.graph_delete_prenode(loop.b, label="draft:RESULT", subagent_session_id=revised["id"])
    assert "rejected" not in result


@pytest.mark.parametrize("read", [True, False])
def test_retirement_counts_only_a_committed_read_and_frees_the_slot(loop, read):
    loop.staff("calculator", "coder")
    brief = loop.brief("calculator", 0, read=read)
    assert "rejected" in loop.write("calculator", 1)
    loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Failed launch")
    if read:
        assert "abandoned" in loop.emit(brief)
        assert "abandoned" in loop.report(brief)
        assert "A person can allow" in loop.write("coder", 1)
    else:
        loop.brief("coder", 0)


def test_critic_first_allows_only_authors_with_its_induced_critic(loop):
    loop.staff("calculator", "coder")
    brief = loop.brief("calculator-critic", 0)
    loop.judge(brief, "FATAL")
    rid = loop.close(brief)
    assert "A person can allow" in loop.write("coder", 1)
    assert loop.brief("calculator", 1)["payload"]["critic_report_id"] == rid


def test_pull_of_two_loops_requires_blessing_and_retires_both_open_briefs(tmp_path):
    share = Share(tmp_path)
    left, right = share.workspace("left"), share.workspace("right")
    a = Loop(left)
    share.pull(right, share.push(left))
    b = Loop(right, a.tid)
    authors, critics = [], []
    for branch, role in [(a, "writer"), (b, "calculator")]:
        branch.staff(role)
        author = branch.brief(role, 0)
        authors.append(author["id"])
        branch.close(author)
        critics.append(branch.brief(role + "-critic", 0, read=False)["id"])
    share.pull(left, share.push(right))
    a.staff("writer", "calculator")
    assert a.row()["dispatch_action"]["state"] == "blessing"
    for role in ("calculator", "writer"):
        assert "A person can allow" in a.write(role, 1)
        assert a.request(role)["core"] == []
    a.b.bless_dispatch(a.tid, refusal_id=a.request("writer")["refusal_id"])
    assert "at round 1" in a.write("writer", 0)
    assert {b["id"] for b in left.open_revision_briefs(target_id=a.tid)} == set(critics)
    new = a.brief("writer", 1)
    assert set(new["payload"]["loop_blessing"]["supersedes"]) == set(authors)
    assert all(left.brief_is_abandoned(bid) for bid in critics)
    a.close(new)
    share.pull(right, share.push(left))
    assert "A person can allow" in b.write("calculator", 2)
    assert b.request("calculator")["core"] == ["writer"]


def test_independent_blessings_stay_contested_in_either_pull_order(tmp_path):
    share = Share(tmp_path)
    left, right = share.workspace("left"), share.workspace("right")
    a = Loop(left)
    a.staff("calculator")
    a.close(a.brief("calculator", 0))
    share.pull(right, share.push(left))
    b = Loop(right, a.tid)
    for branch, role in [(a, "writer"), (b, "digester")]:
        branch.staff(role)
        branch.close(branch.bless(role, 1))
    first, second = share.push(left), share.push(right)
    share.pull(right, first)
    share.pull(left, second)
    for branch in (a, b):
        branch.b.store.target_update(branch.tid, actor="human", active=True)
        branch.staff("writer", "digester")
        assert branch.row()["dispatch_action"]["state"] == "blessing"
        assert "A person can allow" in branch.write("writer", 2)
    restored = a.bless("digester-critic", 2)
    a.judge(restored, "FATAL")
    a.close(restored)
    assert "A person can allow" in a.write("writer", 3)
    a.close(a.brief("digester", 3))


def test_unread_blessing_does_not_reset_the_previous_read(loop):
    loop.staff("calculator", "coder")
    loop.brief("calculator", 0)
    assert "A person can allow" in loop.write("coder", 1)
    loop.b.bless_dispatch(loop.tid, refusal_id=loop.request("coder")["refusal_id"])
    unread = loop.brief("coder", 1, read=False)
    rewritten = loop.brief("coder", 1, read=False)
    assert unread["payload"]["loop_blessing"] == rewritten["payload"]["loop_blessing"]
    loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Dispatch failed")
    assert "A person can allow" in loop.write("coder", 1)
    assert loop.request("coder")["core"] == ["calculator"]


@pytest.mark.parametrize("legacy_report", [True, pytest.param(False, id="guard_abandoned_pin_alone")])
def test_abandoned_legacy_pin_needs_an_answering_report(loop, legacy_report):
    loop.staff("calculator", "coder")
    store = loop.b.store
    brief = store.upsert_communication(
        kind="brief", target_id=loop.tid, revision=0, round=0, role_set="calculator",
        payload={"resolved_success_criteria": [], "abandoned_at": "2026-01-01T00:00:00Z"},
    )
    if legacy_report:
        store.upsert_communication(kind="report", target_id=loop.tid, revision=0, round=0,
                                   role_set="calculator", brief_id=brief["id"], payload={"summary": "done"})
        assert "A person can allow" in loop.write("coder", 1)
    else:
        loop.close(loop.brief("coder", 0))


def test_count_compares_with_the_last_critic_before_the_blessing(loop):
    loop.staff("calculator", "coder")
    loop.close(loop.brief("calculator", 0))
    first = loop.brief("calculator-critic", 0)
    loop.judge(first, "FATAL")
    loop.close(first)
    loop.staff("writer")
    assert loop.row()["open_unapproved"]["count"] == 1
    loop.staff("digester")
    loop.close(loop.bless("digester", 1))
    second = loop.brief("digester-critic", 1)
    loop.judge(second, "NOISSUE")
    loop.close(second)
    assert loop.row()["open_unapproved"] == {"count": 0, "delta": -1, "since_round": 0}


def test_revision_bump_lapses_approval_and_preserves_a_prenodes_original_revision(loop):
    from openphysics.workflow.transitions import inflight_to_completed

    loop.staff("calculator", "coder")
    original = loop.brief("calculator", 0)
    loop.emit(original)
    loop.close(original)
    assert "A person can allow" in loop.write("coder", 1)
    request = loop.request("coder")["refusal_id"]
    loop.b.bless_dispatch(loop.tid, refusal_id=request)
    inflight_to_completed.apply(loop.b.store, loop.tid, actor="system")
    loop.b.store.target_update(loop.tid, actor="human", deliverables=["a second result"])
    with pytest.raises(ValidationError, match="expired"):
        loop.b.bless_dispatch(loop.tid, refusal_id=request)
    owner = loop.brief("calculator", 0)
    assert owner["revision"] == 1
    assert "rejected" not in loop.emit(owner, "y")
    loop.close(owner)
    with loop.b.store.read_transaction() as conn:
        recorded = conn.execute("SELECT new_value FROM change_log WHERE field='origin_brief'").fetchall()
        assert [json.loads(r[0]) for r in recorded] == [{"id": original["id"], "revision": 0}]
    incoming = loop.bless("coder", 1)
    assert "rejected" not in loop.emit(incoming, "z")


def test_only_the_blessed_author_can_change_a_legacy_prenode_on_this_revision(loop):
    loop.staff("calculator", "coder")
    store = loop.b.store
    store.store_prenode(target=loop.tid, revision=0, role_set="calculator",
                        label_stem="result", description="Result", content="legacy")
    incoming = loop.brief("coder", 0)
    assert "rejected" in loop.emit(incoming, "reworked")
    assert "rejected" in graph_tools.graph_delete_prenode(
        loop.b, label="draft:RESULT", subagent_session_id=incoming["id"]
    )
    loop.close(incoming)
    loop.staff("digester")
    blessed = loop.bless("digester", 1)
    assert "rejected" not in loop.emit(blessed, "reworked")


def test_a_bound_retired_critic_cannot_judge_or_write(loop):
    loop.staff("calculator", "coder")
    brief = loop.brief("calculator-critic", 0)
    loop.b.target_transition(loop.tid, to_state="ready", actor="human", reason="Failed launch")
    with pytest.raises(ValidationError, match="abandoned"):
        comm_tools.get_brief(loop.b, brief_id=brief["id"], subagent_session_id="late")
    verdict = comm_tools.judge_target_completion(loop.b, hash=loop.b.store.live_product_hash(
        Product(kind="target_completion", ref=loop.tid)), verdict="FATAL", feedback="Inspect",
        subagent_session_id=brief["id"])
    assert "abandoned" in verdict
    assert "abandoned" in loop.report(brief)
    assert "abandoned" in graph_tools.graph_store_prenodes_batch(
        loop.b, prenodes=[{"label_stem": "z", "content": "z", "description": "z"}],
        subagent_session_id=brief["id"])
    assert "abandoned" in graph_tools.graph_delete_prenode(
        loop.b, label="draft:Z", subagent_session_id=brief["id"])


def test_blessing_and_pin_are_outside_the_agent_tools(loop):
    from openphysics.mcp.server import build_registry

    import inspect

    # Follow the handlers' module helpers and calls into the service, including
    # decorated handlers and methods looked up by a literal name.
    registry = build_registry()
    assert not any("bless" in tool_id for tool_id in registry)
    pending = [handler for _, handler in registry.values()]
    seen = set()
    while pending:
        fn = inspect.unwrap(pending.pop())
        if fn in seen:
            continue
        seen.add(fn)
        names = fn.__code__.co_names
        assert "bless_dispatch" not in (*names, *fn.__code__.co_consts), fn.__qualname__
        for name in names:
            for helper in (fn.__globals__.get(name), getattr(BackendService, name, None)):
                if inspect.isfunction(helper) and helper.__module__.startswith("openphysics."):
                    pending.append(helper)
    loop.staff("calculator")
    for key in ("loop_blessing", "read_before_abandonment", "abandoned_at", "abandoned_by",
                "abandon_reason", "resolved_success_criteria"):
        result = comm_tools.write_brief(
            loop.b, target_label=loop.label, role_set="calculator", round=0,
            payload={"objective": "Work", "success_criteria": [], "failure_modes": [], key: []},
        )
        assert "rejected" in result and key in result


def test_replacement_critic_on_a_new_key_retires_only_after_legal_write(loop):
    loop.staff("calculator")
    loop.close(loop.brief("calculator", 0))
    earlier = loop.brief("calculator-critic", 0)
    loop.judge(earlier, "FATAL")
    loop.b.store.upsert_communication(kind="report", target_id=loop.tid, revision=0, round=2,
                                      role_set="calculator", payload={"summary": "A later round"})
    assert "above 2" in loop.report(earlier)
    loop.staff("calculator--coder")
    key = "calculator-critic--coder-critic"
    assert loop.row()["next_dispatch"] == {"role_set": key, "round": 3}
    assert "at round 3" in loop.write(key, 2)
    assert not loop.b.store.brief_is_abandoned(earlier["id"])
    loop.brief(key, 3)
    assert loop.b.store.brief_is_abandoned(earlier["id"])


def test_bumping_the_revision_frees_a_disjoint_author(loop):
    from openphysics.workflow.transitions import inflight_to_completed

    loop.staff("calculator", "coder")
    loop.close(loop.brief("calculator", 0))
    assert "rejected" in loop.write("coder", 1)
    inflight_to_completed.apply(loop.b.store, loop.tid, actor="system")
    loop.b.store.target_update(loop.tid, actor="human", deliverables=["a new result"])
    assert loop.brief("coder", 0)["revision"] == 1


def test_a_history_change_expires_an_unused_allowance(loop):
    loop.staff("calculator", "coder")
    loop.close(loop.brief("calculator", 0))
    assert "A person can allow" in loop.write("coder", 1)
    old = loop.request("coder")["refusal_id"]
    loop.b.bless_dispatch(loop.tid, refusal_id=old)
    loop.brief("calculator-critic", 0)
    assert "A person can allow" in loop.write("coder", 1)
    assert loop.request("coder")["refusal_id"] != old
    with pytest.raises(ValidationError, match="expired"):
        loop.b.bless_dispatch(loop.tid, refusal_id=old)


def test_more_common_roles_win_and_the_row_reads_products_once(loop, monkeypatch):
    loop.staff("calculator--coder--writer")
    loop.close(loop.brief("calculator--coder--writer", 0))
    loop.staff("calculator--coder", "writer")
    reads = []
    enumerate_products = loop.b.store.open_product_approval_rows_for_target

    def counted(**kwargs):
        reads.append(kwargs["target_id"])
        return enumerate_products(**kwargs)

    monkeypatch.setattr(loop.b.store, "open_product_approval_rows_for_target", counted)
    row = loop.row()
    assert row["next_dispatch"] == {"role_set": "calculator-critic--coder-critic", "round": 1}
    assert reads == [loop.tid]


def test_recomposition_during_a_row_read_cannot_split_its_snapshot(loop, monkeypatch):
    loop.staff("calculator")
    loop.close(loop.brief("calculator", 0))
    peer = Loop(loop.b.store, loop.tid)
    load = loop.b.store.current_revision_communications
    changed = False

    def change_after_first_read(**kwargs):
        nonlocal changed
        rows = load(**kwargs)
        if not changed:
            changed = True
            peer.staff("calculator--coder")
        return rows

    monkeypatch.setattr(loop.b.store, "current_revision_communications", change_after_first_read)
    assert loop.row()["next_dispatch"] == {"role_set": "calculator-critic", "round": 0}
    assert changed
    assert loop.row()["next_dispatch"] == {"role_set": "calculator-critic--coder-critic", "round": 1}


def test_unspent_blessings_survive_restaffing_until_a_dispatch_uses_one(loop):
    loop.staff("calculator", "coder")
    loop.close(loop.brief("calculator", 0))
    assert "A person can allow" in loop.write("coder", 1)
    loop.b.bless_dispatch(loop.tid, refusal_id=loop.request("coder")["refusal_id"])
    loop.staff("writer")
    assert loop.row()["dispatch_action"]["state"] == "restaff"
    assert "A person can allow" in loop.write("writer", 1)
    loop.b.bless_dispatch(loop.tid, refusal_id=loop.request("writer")["refusal_id"])
    loop.staff("coder", "writer")
    action = loop.row()["dispatch_action"]
    assert action["state"] == "choose" and set(action["keys"]) == {"coder", "writer"}
    loop.close(loop.brief("coder", action["round"]))
    assert "A person can allow" in loop.write("writer", 2)
