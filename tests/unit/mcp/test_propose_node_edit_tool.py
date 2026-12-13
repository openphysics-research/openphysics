"""`graph.propose_node_edit`: registry wiring, brief-derived proposer, and the
confirmation the agent reads back.

The formatter is exercised through the real corpus, not a fake, because the
no-echo rule is the thing under test: the confirmation names which fields were
proposed, never their bodies.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import openphysics.formatting as formatting
from openphysics.errors import NotFoundError, ValidationError
from openphysics.formatting.graph import format_propose_node_edit
from openphysics.mcp import graph_tools
from openphysics.mcp._error_envelope import ENVELOPE_ATTRIBUTE
from openphysics.mcp.server import build_registry


class _FakeStore:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._result = result or {
            "id": 7,
            "subject_kind": "node",
            "subject": "A",
            "subject_label_snapshot": "A",
            "proposer": "agent",
            "rationale": "r",
            "created_at": "2026-08-31T00:00:00Z",
            "proposed_fields": ["content"],
        }
        self._error = error

    def propose_node_edit(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._result


def _backend(store: _FakeStore, brief=None) -> SimpleNamespace:
    return SimpleNamespace(
        live_brief_write=lambda brief: nullcontext(),
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda subagent_session_id=None: brief,
    )


# --- registry wiring -------------------------------------------------------


def test_the_tool_is_registered_as_a_translated_graph_write() -> None:
    metadata, handler = build_registry()["graph.propose_node_edit"]
    assert metadata.namespace == "graph"
    assert metadata.classification == "writeable_artifact"
    assert getattr(handler, ENVELOPE_ATTRIBUTE) == "format_propose_node_edit"
    assert set(metadata.signature.parameters) == {
        "label",
        "content",
        "description",
        "dependencies",
        "variables_introduced",
        "variables_used",
        "assumptions",
        "rationale",
        "subagent_session_id",
    }


def test_only_label_and_rationale_are_required() -> None:
    metadata, _ = build_registry()["graph.propose_node_edit"]
    import inspect

    required = {
        name
        for name, parameter in metadata.signature.parameters.items()
        if parameter.default is inspect.Parameter.empty
    }
    assert required == {"label", "rationale"}


# --- handler ---------------------------------------------------------------


def test_every_proposed_field_reaches_the_store() -> None:
    store = _FakeStore()
    graph_tools.graph_propose_node_edit(
        _backend(store),
        label="A",
        rationale="sign flip",
        content="c",
        description="d",
        dependencies=["UP"],
        variables_introduced=["x"],
        variables_used=["y"],
        assumptions=["a"],
    )
    assert store.calls == [
        {
            "label": "A",
            "content": "c",
            "description": "d",
            "dependencies": ["UP"],
            "variables_introduced": ["x"],
            "variables_used": ["y"],
            "assumptions": ["a"],
            "rationale": "sign flip",
            "proposer": None,
        }
    ]


def test_a_bound_brief_names_the_proposing_role_set() -> None:
    store = _FakeStore()
    backend = _backend(
        store, brief=({"id": "brief-1", "role_set": "calculator"}, "sub-123", "1")
    )
    graph_tools.graph_propose_node_edit(
        backend, label="A", content="c", rationale="r", subagent_session_id="sub-123"
    )
    assert store.calls[-1]["proposer"] == "calculator"


def test_an_unbound_call_leaves_the_proposer_to_the_store_default() -> None:
    store = _FakeStore()
    graph_tools.graph_propose_node_edit(
        _backend(store), label="A", content="c", rationale="r"
    )
    assert store.calls[-1]["proposer"] is None


@pytest.mark.parametrize(
    "error",
    [
        ValidationError("A proposal must propose at least one of content, ..."),
        NotFoundError("No node or prenode found for NOPE."),
    ],
)
def test_a_domain_refusal_renders_through_this_tools_formatter(error) -> None:
    text = graph_tools.graph_propose_node_edit(
        _backend(_FakeStore(error=error)), label="A", rationale="r"
    )
    assert text.startswith("graph.propose_node_edit rejected:")
    assert str(error) in text


# --- formatter -------------------------------------------------------------


def test_the_confirmation_names_the_fields_and_never_their_bodies() -> None:
    text = format_propose_node_edit(
        {
            "id": 7,
            "subject_kind": "node",
            "subject": "A",
            "proposer": "calculator",
            "rationale": "the second term has the wrong sign",
            "created_at": "2026-08-31T00:00:00Z",
            "proposed_fields": ["content", "assumptions"],
        }
    )
    assert text == (
        "Proposed edit 7 on A: content, assumptions. "
        "Nothing is written until the user reviews the diff and accepts it."
    )


def test_the_confirmation_names_a_prenode_subject_by_its_handle() -> None:
    text = format_propose_node_edit(
        {
            "id": 2,
            "subject_kind": "prenode",
            "subject": "draft:HUSK",
            "proposed_fields": ["description"],
        }
    )
    assert text.startswith("Proposed edit 2 on draft:HUSK: description.")


def test_the_formatter_is_re_exported_from_the_corpus() -> None:
    assert formatting.format_propose_node_edit is format_propose_node_edit
