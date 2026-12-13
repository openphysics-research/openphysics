"""Unit tests for the ``openphysics target`` Layer-2 group.

Covers the request-routing (``_route``) and the dual-use ``target`` formatters
in isolation from the daemon transport (shared, smoke-tested via Layer 1).
"""

from __future__ import annotations

import argparse

import pytest

from openphysics import formatting
from openphysics.cli_targets import _content_body, _route, add_parser


def _ns(**kw) -> argparse.Namespace:
    base = {
        "label": None,
        "type": None,
        "deliverables": None,
        "suggested_stages": None,
        "dependencies": None,
        "one_off_instructions": None,
        "reason": None,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(list(argv))


def test_stage_flag_populates_canonical_field_for_create_and_update() -> None:
    created = _parse(
        "target", "create", "--label", "L", "--stage", "regularize",
        "--stage", "renormalize",
    )
    assert created.suggested_stages == ["regularize", "renormalize"]
    assert _content_body(created, partial=False)["suggested_stages"] == [
        "regularize",
        "renormalize",
    ]

    updated = _parse("target", "update", "L", "--stage", "rederive")
    assert updated.suggested_stages == ["rederive"]
    assert _content_body(updated, partial=True) == {
        "suggested_stages": ["rederive"]
    }


def test_route_list_maps_state_and_active_to_query() -> None:
    method, path, body, query, fmt = _route(
        _ns(target_command="list", state="ready", active=True)
    )
    assert (method, path, body) == ("GET", "/targets", None)
    assert query == {"state": "ready", "active": "true"}
    assert fmt is formatting.format_target_list


def test_route_list_no_filters_sends_no_query() -> None:
    _, _, _, query, _ = _route(_ns(target_command="list", state=None, active=None))
    assert query is None


def test_route_create_sends_full_body() -> None:
    method, path, body, _, fmt = _route(
        _ns(
            target_command="create",
            label="L",
            type="essential",
            deliverables=["d"],
            suggested_stages=[],
            dependencies=[],
            one_off_instructions=[],
        )
    )
    assert (method, path) == ("POST", "/target/create")
    # A full body carries every content field (even the empty lists), plus the
    # state the CLI asks for outright rather than leaving to a default.
    assert body == {
        "label": "L",
        "type": "essential",
        "deliverables": ["d"],
        "suggested_stages": [],
        "dependencies": [],
        "one_off_instructions": [],
        "state": "draft",
    }
    assert fmt is formatting.format_target_create


def test_route_create_asks_for_ready_only_with_the_flag() -> None:
    """`create` lands a draft like the panels' **+ Add target**; `--ready` is
    how the command line asks for a dispatchable target instead."""
    _, _, drafted, _, _ = _route(_ns(target_command="create", label="L"))
    _, _, readied, _, _ = _route(
        _ns(target_command="create", label="L", ready=True)
    )

    assert drafted["state"] == "draft"
    assert readied["state"] == "ready"


def test_the_ready_flag_is_on_create_only() -> None:
    """`propose` writes a draft proposal by definition, and its endpoint takes
    no `state` at all."""
    assert _parse("target", "create", "--label", "L", "--ready").ready is True
    assert _parse("target", "create", "--label", "L").ready is False
    with pytest.raises(SystemExit):
        _parse("target", "propose", "--label", "L", "--ready")


def test_the_transition_positional_reads_as_a_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The value is unchanged; the help text calls the destination what every
    other surface calls it — a target's status."""
    assert _parse("target", "transition", "T", "ready").to_state == "ready"

    with pytest.raises(SystemExit):
        _parse("target", "transition", "--help")
    help_text = capsys.readouterr().out
    assert "to_status" in help_text
    assert "to_state" not in help_text


def test_route_update_sends_only_supplied_fields() -> None:
    # Omitted list fields default to None and must NOT be sent (sending [] would
    # clear the collection on a partial patch).
    _, path, body, _, _ = _route(
        _ns(target_command="update", id="T1", label="New", type=None)
    )
    assert path == "/target/T1/update"
    assert body == {"label": "New"}


def test_route_active_and_transition_and_delete() -> None:
    _, p_active, b_active, _, _ = _route(
        _ns(target_command="active", id="T1", value="true")
    )
    assert (p_active, b_active) == ("/target/T1/active", {"active": True})

    _, p_trans, b_trans, _, _ = _route(
        _ns(target_command="transition", id="T1", to_state="ready", reason="go")
    )
    assert (p_trans, b_trans) == ("/target/T1/transition", {"to_state": "ready", "reason": "go"})

    _, p_del, b_del, _, _ = _route(_ns(target_command="delete", id="T1"))
    assert (p_del, b_del) == ("/target/T1/delete", {})


def test_route_complete_sends_reason_only_when_given() -> None:
    _, path, body, _, fmt = _route(
        _ns(target_command="complete", id="T1", reason="called it done")
    )
    assert (path, body) == ("/target/T1/complete", {"reason": "called it done"})
    assert fmt is formatting.format_target_transition

    _, _, bare, _, _ = _route(_ns(target_command="complete", id="T1", reason=None))
    assert bare == {}


def test_complete_parses_with_an_optional_reason() -> None:
    assert _parse("target", "complete", "L").reason is None
    assert _parse("target", "complete", "L", "--reason", "done").reason == "done"


def test_content_body_partial_drops_none() -> None:
    body = _content_body(_ns(label="L", deliverables=None), partial=True)
    assert body == {"label": "L"}


def test_format_target_list_marks_active() -> None:
    out = formatting.format_target_list(
        [
            {"id": "T1", "state": "ready", "type": "essential", "label": "A", "active": True},
            {"id": "T2", "state": "draft", "type": "stretch", "label": "B", "active": False},
        ]
    )
    lines = out.splitlines()
    assert lines[0].startswith("* `A`")
    assert lines[1].startswith("  `B`")


def test_format_target_list_empty() -> None:
    assert formatting.format_target_list([]) == "No targets."


def test_format_target_create_confirmation_and_error() -> None:
    ok = formatting.format_target_create(
        {"ok": True, "target": {"id": "T1", "label": "A", "state": "ready", "active": False}}
    )
    assert "Created target `A` [ready] active=False." == ok
    err = formatting.format_target_create({"ok": False, "errors": ["bad type"]})
    assert "rejected" in err and "bad type" in err


def test_format_target_active_and_delete() -> None:
    assert (
        formatting.format_target_active(
            {"ok": True, "target": {"id": "T1", "label": "A", "active": True}}
        )
        == "Target `A`: active=True."
    )
    assert (
        formatting.format_target_delete(
            {"ok": True, "id": "T1", "label": "A", "deleted": True}
        )
        == "Deleted target `A`."
    )
