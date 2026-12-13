"""Unit tests for the ``openphysics node`` Layer-2 graph-writes group."""

from __future__ import annotations

import argparse

import pytest

from openphysics import formatting
from openphysics.cli_node import _route


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_route_flag_carries_reason() -> None:
    method, path, body, _ = _route(_ns(node_command="flag", label="X", reason="why"))
    assert (method, path, body) == ("POST", "/node/X/flag", {"reason": "why"})


def test_route_lifecycle_verbs() -> None:
    cases = {
        "unflag": "/node/X/unflag",
        "lock": "/node/X/lock",
        "unlock": "/node/X/unlock",
        "delete": "/node/X/delete",
    }
    for cmd, path in cases.items():
        _, got_path, _, _ = _route(_ns(node_command=cmd, label="X", repair=False, flag_token=None))
        assert got_path == path


@pytest.mark.parametrize("token", ["shown", ""])
def test_unflag_parses_and_sends_the_shown_token(token: str) -> None:
    from openphysics.cli_node import add_parser

    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["node", "unflag", "X", "--flag-token", token])
    assert _route(args)[:3] == ("POST", "/node/X/unflag", {"flag_token": token})


def test_route_delete_sends_repair_only_when_asked() -> None:
    assert _route(_ns(node_command="delete", label="X", repair=False))[2] == {}
    assert _route(_ns(node_command="delete", label="X", repair=True))[2] == {"repair": True}


def test_delete_parses_repair_and_it_reaches_the_route() -> None:
    from openphysics.cli_node import add_parser

    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command"))
    for argv, body in (
        (["node", "delete", "X"], {}),
        (["node", "delete", "X", "--repair"], {"repair": True}),
    ):
        method, path, got, _ = _route(parser.parse_args(argv))
        assert (method, path, got) == ("POST", "/node/X/delete", body)


def test_route_judge_carries_verdict_and_feedback() -> None:
    method, path, body, _ = _route(
        _ns(node_command="judge", label="X", verdict="WARNING", feedback="off by 2")
    )
    assert (method, path, body) == (
        "POST",
        "/node/X/judge",
        {"verdict": "WARNING", "feedback": "off by 2"},
    )


def test_route_rename_and_annotate() -> None:
    _, p_rename, b_rename, _ = _route(
        _ns(node_command="rename", label="X", new_label="Y")
    )
    assert (p_rename, b_rename) == ("/node/X/rename", {"new_label": "Y"})
    _, p_anno, b_anno, fmt = _route(_ns(node_command="annotate", label="X", content="c"))
    assert (p_anno, b_anno) == ("/node/X/annotate", {"content": "c"})
    assert fmt is formatting.format_annotation_write_human


def test_route_create_parses_json_body() -> None:
    _, path, body, _ = _route(
        _ns(node_command="create", body='{"label":"X","description":"d"}')
    )
    assert path == "/node"
    assert body == {"label": "X", "description": "d"}


def test_route_create_rejects_non_object_body() -> None:
    with pytest.raises(ValueError):
        _route(_ns(node_command="create", body="[1, 2]"))


def test_route_resolve_default_empty_body() -> None:
    _, path, body, _ = _route(
        _ns(node_command="resolve", draft_handle="draft:foo", body="{}")
    )
    assert path == "/draft/draft:foo/resolution"
    assert body == {}


def _real_node_write_result(*, warnings=None):
    """A ``_json_safe``'d ``NodeWriteResult`` — the shape the daemon returns from
    flag/unflag/lock/unlock/rename/store. Built from the real
    dataclass so the formatter is tested against the true serialization."""
    from openphysics.common import NodeRecord
    from openphysics.service import _json_safe
    from openphysics.store.node_models import NodeWriteResult

    node = NodeRecord(
        label="X",
        description="d",
        content="c",
        status="provisional",
        review_state="unreviewed",
        reviewed_at=None,
        reviewed_by=None,
        flagged=True,
        flag_reason="reason",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        status_changed_at="2026-01-01T00:00:00Z",
        status_changed_by="human",
    )
    result = NodeWriteResult(node=node, operation="flag")
    result.warnings = list(warnings or [])
    return _json_safe(result)


def test_node_write_human_renders_label_status_flag_and_warnings() -> None:
    out = formatting.format_node_write_human(
        _real_node_write_result(warnings=["malformed paper_reference"]),
        verb="Flagged",
    )
    # The verb carries the flag state once — never "Flagged ... flagged."
    assert out.splitlines()[0] == "Flagged X [provisional]."
    assert "malformed paper_reference" in out


def test_route_delete_uses_delete_formatter() -> None:
    _, _, _, fmt = _route(_ns(node_command="delete", label="X", repair=False))
    assert fmt is formatting.format_delete_node_human


def test_delete_formatter_uses_real_DeleteResult_shape() -> None:
    # The daemon returns a serialized DeleteResult — {deleted_label,
    # affected_dependents, warnings}, NO node/label. Test against the real shape.
    from openphysics.service import _json_safe
    from openphysics.store.node_models import DeleteResult

    result = _json_safe(DeleteResult(deleted_label="ENERGY", affected_dependents=["PRESSURE"]))
    out = formatting.format_delete_node_human(result)
    assert "Deleted ENERGY." in out
    assert "PRESSURE" in out


def test_annotation_write_human() -> None:
    out = formatting.format_annotation_write_human({"annotation_id": 7, "content": "note"})
    assert out == "Annotation 7 written: note"
