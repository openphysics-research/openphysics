"""Read a real dispatch row, then follow it through the brief or completion tool."""

import re

import pytest

from openphysics.formatting import format_workflow_get_status
from openphysics.formatting.subscriptions import render_subscription
from openphysics.mcp import comm_tools, target_tools
from tests.integration.workflow.test_dispatch_refusals import fork, items
from tests.integration.workflow.test_revision_review_loop import loop


def rendered_rows(row):
    sub = {"subscription_id": "dispatch_state", "status": "available",
           "data": {"dispatch_state": [row]}}
    styled = format_workflow_get_status({"subscriptions": {"dispatch_state": sub}})
    prefix = f"- {row['label']} ["
    return (next(line for line in styled.splitlines() if line.startswith(prefix)),
            next(line.strip() for line in render_subscription(sub) if line.strip().startswith(prefix)))


def write_proposal(loop, row):
    styled, plain = rendered_rows(row)
    proposal = re.search(r"next: brief ([\w-]+) r(\d+)\b", styled)
    assert proposal, styled
    key, number = proposal[1], int(proposal[2])
    assert row["next_dispatch"] == {"role_set": key, "round": number}
    assert f"next: dispatch {row['dispatch_action']['side']}" in plain
    assert "Brief written:" in loop.write(key, number)


@pytest.mark.parametrize("allow_alternative", [False, True])
def test_allowed_key_with_a_different_round_open(tmp_path, allow_alternative):
    share, a, b = fork(tmp_path)
    for branch in (a, b):
        branch.staff("calculator", "writer")
    old = a.brief("calculator", 0, read=False)
    b.close(b.brief("calculator", 0))
    critic = b.brief("calculator-critic", 0)
    b.judge(critic, "SERIOUS")
    b.close(critic)
    later = b.brief("calculator", 1, read=False)
    share.pull(a.b.store, share.push(b.b.store))
    assert "A person can allow" in a.write("calculator", 1)
    a.b.bless_dispatch(a.tid, refusal_id=a.request("calculator")["refusal_id"])

    if allow_alternative:
        assert "A person can allow" in a.write("writer", 1)
        a.b.bless_dispatch(a.tid, refusal_id=a.request("writer")["refusal_id"])
        row = a.row()
        assert row["next_dispatch"] == {"role_set": "writer", "round": 1}
        write_proposal(a, row)
        return

    row = a.row()
    assert row["next_dispatch"] is None
    action = row["dispatch_action"]
    assert (action["state"], action["round"], action["brief_ids"]) == ("open", 0, (old["id"],))
    assert old["id"] in a.write("calculator", 1)
    for line in rendered_rows(row):
        assert f"brief {old['id']} is open" in line and "fresh subagent" in line
    comm_tools.get_brief(a.b, brief_id=old["id"], subagent_session_id=old["id"])
    assert a.b.store.get_communication(old["id"])["payload"]["resolved_success_criteria"] is not None
    assert not a.b.store.brief_is_abandoned(later["id"])


@pytest.mark.parametrize("reviewed", [False, True], ids=["scout-reserves-slot", "two-review-loops"])
def test_blessing_with_open_briefs_names_what_the_tool_can_do(tmp_path, reviewed):
    share, a, b = fork(tmp_path)
    role = "writer" if reviewed else "scout"
    a.staff(role, "calculator")
    first = a.brief(role, 0)
    b.staff("calculator")
    second = b.brief("calculator", 0, read=False)
    share.pull(a.b.store, share.push(b.b.store))
    row = a.row()
    action = row["dispatch_action"]
    assert action["state"] == "blessing"
    assert set(action["brief_ids"]) == {first["id"], second["id"]}
    for line in rendered_rows(row):
        assert first["id"] in line and second["id"] in line and "await their reports" in line
        assert ("asks the user to allow it" in line) == reviewed

    answer = a.write("calculator", 1)
    if reviewed:
        assert "A person can allow" in answer
        a.b.bless_dispatch(a.tid, refusal_id=a.request("calculator")["refusal_id"])
        write_proposal(a, a.row())
        assert a.b.store.brief_is_abandoned(first["id"])
    else:
        assert first["id"] in answer
        assert items(a) == []
        a.close(first)
        row = a.row()
        assert row["dispatch_action"]["brief_ids"] == (second["id"],)
        for line in rendered_rows(row):
            assert f"brief {second['id']} is open" in line
        comm_tools.get_brief(a.b, brief_id=second["id"], subagent_session_id=second["id"])
        assert a.b.store.get_communication(second["id"])["payload"]["resolved_success_criteria"] is not None


def test_allowed_restaff_names_the_key_and_its_missing_tool(tmp_path):
    share, a, b = fork(tmp_path)
    for branch, key in ((a, "calculator"), (b, "writer")):
        branch.staff(key)
        author = branch.brief(key, 0)
        if key == "calculator":
            assert "Stored" in branch.emit(author)
        branch.close(author)
    share.pull(a.b.store, share.push(b.b.store))
    a.staff("calculator", "writer")
    assert "A person can allow" in a.write("writer-critic", 1)
    a.b.bless_dispatch(a.tid, refusal_id=a.request("writer-critic")["refusal_id"])
    assert "critic that can use comm.judge_prenode" in a.write("writer-critic", 1)
    assert "A person can allow" in a.write("calculator-critic", 1)
    rid = a.request("calculator-critic")["refusal_id"]
    for line in rendered_rows(a.row()):
        assert "writer-critic, which the user allowed, can use comm.judge_prenode" in line
        assert f"'calculator-critic' (request {rid})" in line
    a.staff("calculator")
    for line in rendered_rows(a.row()):
        assert "writer-critic, which the user allowed, is composed" in line
        assert rid in line
    assert "not a composed staff-member key" in a.write("writer-critic", 1)
    a.b.bless_dispatch(a.tid, refusal_id=rid)
    write_proposal(a, a.row())


def test_restaff_keeps_the_targets_working_completion_route(loop):
    loop.staff("scout", "calculator")
    loop.b.set_config(values={"workflow.auto_target": True}, actor="human")
    loop.close(loop.brief("scout", 0))
    loop.staff("calculator")
    row = loop.row()
    assert row["dispatch_action"]["state"] == "restaff"
    for line in rendered_rows(row):
        assert "restaff with the author the loop awaits, or complete the target" in line
    target_tools.target_complete(loop.b, label=loop.label, reason="Result delivered")
    assert loop.b.store.target_get(loop.tid)["state"] == "completed"


@pytest.mark.parametrize("allow_writer", [False, True])
def test_every_outstanding_request_survives_beside_a_writable_proposal(loop, allow_writer):
    loop.staff("calculator", "writer", "coder")
    loop.close(loop.brief("calculator", 0))
    for key in ("writer-critic", "coder-critic"):
        assert "A person can allow" in loop.write(key, 1)
    if allow_writer:
        loop.b.bless_dispatch(loop.tid, refusal_id=loop.request("writer-critic")["refusal_id"])
    row = loop.row()
    requests = [item["meta"] for item in items(loop)]
    assert {request["role_set"] for request in requests} == (
        {"coder-critic"} if allow_writer else {"coder-critic", "writer-critic"}
    )
    for line in rendered_rows(row):
        for request in requests:
            assert line.count(f"'{request['role_set']}' (request {request['refusal_id']})") == 1
    write_proposal(loop, row)


@pytest.mark.parametrize("selected", ["calculator-critic", "coder-critic"])
def test_guard_each_rendered_choice_writes_its_round(loop, selected):
    loop.staff("calculator--coder")
    loop.close(loop.brief("calculator--coder", 0))
    loop.staff("calculator", "coder")
    row = loop.row()
    for line in rendered_rows(row):
        assert "next: brief calculator-critic r1 or coder-critic r1" in line
    assert "Brief written:" in loop.write(selected, row["dispatch_action"]["round"])


@pytest.mark.parametrize(("selected", "number"), [("writer", 0), ("calculator-critic", 1)])
def test_guard_each_allowed_choice_writes_its_own_round(tmp_path, selected, number):
    share, a, b = fork(tmp_path)
    for branch in (a, b):
        branch.staff("writer")
        branch.brief("writer", 0)
    share.pull(a.b.store, share.push(b.b.store))
    a.staff("writer", "calculator")
    for key in ("writer", "calculator-critic"):
        assert "A person can allow" in a.write(key, 0)
        a.b.bless_dispatch(a.tid, refusal_id=a.request(key)["refusal_id"])
    row = a.row()
    assert row["dispatch_action"]["state"] == "choose"
    for line in rendered_rows(row):
        assert "writer r0" in line and "calculator-critic r1" in line
    assert "Brief written:" in a.write(selected, number)
