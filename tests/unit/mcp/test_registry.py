"""Unit tests for :mod:`openphysics.mcp.registry`."""

from __future__ import annotations

import sys
import types

import pytest

from openphysics.mcp._signatures import (
    optional_param,
    required_param,
    tool_signature,
)
from openphysics.mcp.registry import (
    ToolMetadata,
    collect_registry,
    mcp_tool,
)


def _tool_ids(registry, *, classification=None, capability_owner=None, namespace=None):
    """Filter a collected registry by a single metadata field (test helper)."""
    return [
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if (classification is None or metadata.classification == classification)
        and (capability_owner is None or metadata.capability_owner == capability_owner)
        and (namespace is None or metadata.namespace == namespace)
    ]


def _fresh_module(name: str) -> types.ModuleType:
    """Allocate (or refresh) a synthetic module and register it in sys.modules.

    The decorator looks up ``sys.modules[handler.__module__]`` to find the
    bucket it appends to; tests fabricate a module so each case can build its
    own clean tool list without bleeding into others.
    """

    module = types.ModuleType(name)
    sys.modules[name] = module
    return module


def _attach(module: types.ModuleType, handler):
    handler.__module__ = module.__name__
    return handler


def test_decorator_appends_metadata_and_handler_to_module_bucket():
    module = _fresh_module("openphysics_test_registry_module_a")

    @mcp_tool(
        tool_id="test.foo",
        namespace="test",
        classification="graph_walking",
        signature=tool_signature(required_param("label", str)),
        description="Test tool foo.",
    )
    def foo(*, label: str) -> str:
        return f"foo:{label}"

    _attach(module, foo)
    # Re-run the decorator with the patched __module__ so the bucket lands on `module`.
    foo = mcp_tool(
        tool_id="test.foo",
        namespace="test",
        classification="graph_walking",
        signature=tool_signature(required_param("label", str)),
        description="Test tool foo.",
    )(foo)

    assert hasattr(module, "__mcp_tools__")
    assert len(module.__mcp_tools__) == 1
    metadata, handler = module.__mcp_tools__[0]
    assert handler is foo
    assert metadata.tool_id == "test.foo"
    assert metadata.namespace == "test"
    assert metadata.classification == "graph_walking"
    assert metadata.handler_module == module.__name__
    assert metadata.capability_owner is None
    assert foo.__mcp_metadata__ is metadata


def test_collect_registry_indexes_modules_by_tool_id():
    module = _fresh_module("openphysics_test_registry_module_b")

    def alpha(*, x: int) -> str:
        return str(x)

    def beta() -> str:
        return "beta"

    alpha = _attach(module, alpha)
    beta = _attach(module, beta)
    alpha = mcp_tool(
        tool_id="namespace.alpha",
        namespace="namespace",
        classification="writeable_artifact",
        signature=tool_signature(required_param("x", int)),
    )(alpha)
    beta = mcp_tool(
        tool_id="namespace.beta",
        namespace="namespace",
        classification="graph_walking",
        signature=tool_signature(),
    )(beta)

    registry = collect_registry([module])
    assert set(registry) == {"namespace.alpha", "namespace.beta"}
    assert registry["namespace.alpha"][1] is alpha
    assert registry["namespace.beta"][1] is beta


def test_collect_registry_raises_on_duplicate_tool_id():
    module_a = _fresh_module("openphysics_test_registry_module_c1")
    module_b = _fresh_module("openphysics_test_registry_module_c2")

    def first() -> str:
        return "first"

    def second() -> str:
        return "second"

    first = _attach(module_a, first)
    second = _attach(module_b, second)
    mcp_tool(
        tool_id="dup.tool",
        namespace="dup",
        classification="graph_walking",
        signature=tool_signature(),
    )(first)
    mcp_tool(
        tool_id="dup.tool",
        namespace="dup",
        classification="graph_walking",
        signature=tool_signature(),
    )(second)

    with pytest.raises(ValueError, match="Duplicate tool id"):
        collect_registry([module_a, module_b])


def test_query_helpers_partition_by_classification_and_owner():
    module = _fresh_module("openphysics_test_registry_module_d")

    def walking() -> str:
        return ""

    def prenode() -> str:
        return ""

    def cap_lit() -> str:
        return ""

    def cap_math() -> str:
        return ""

    handlers = [walking, prenode, cap_lit, cap_math]
    for handler in handlers:
        _attach(module, handler)

    mcp_tool(
        tool_id="ns.walking",
        namespace="ns",
        classification="graph_walking",
        signature=tool_signature(),
    )(walking)
    mcp_tool(
        tool_id="ns.prenode",
        namespace="ns",
        classification="prenode_specific",
        signature=tool_signature(),
    )(prenode)
    mcp_tool(
        tool_id="cap.literature.x",
        namespace="cap",
        classification="capability",
        signature=tool_signature(),
        capability_owner="literature",
    )(cap_lit)
    mcp_tool(
        tool_id="cap.mathematica.y",
        namespace="cap",
        classification="capability",
        signature=tool_signature(),
        capability_owner="mathematica",
    )(cap_math)

    registry = collect_registry([module])
    assert _tool_ids(registry, classification="graph_walking") == ["ns.walking"]
    assert _tool_ids(registry, classification="prenode_specific") == ["ns.prenode"]
    assert _tool_ids(registry, capability_owner="literature") == ["cap.literature.x"]
    assert _tool_ids(registry, capability_owner="mathematica") == ["cap.mathematica.y"]
    assert set(_tool_ids(registry, namespace="cap")) == {
        "cap.literature.x",
        "cap.mathematica.y",
    }


def test_signature_helpers_emit_kw_only_params():
    sig = tool_signature(
        required_param("label", str),
        optional_param("limit", int, 10),
    )
    parameters = list(sig.parameters.values())
    assert all(p.kind is p.KEYWORD_ONLY for p in parameters)
    assert parameters[0].name == "label"
    assert parameters[0].default is parameters[0].empty
    assert parameters[1].name == "limit"
    assert parameters[1].default == 10
    assert sig.return_annotation is str


def test_tool_metadata_is_frozen():
    metadata = ToolMetadata(
        tool_id="x.y",
        namespace="x",
        classification="graph_walking",
        signature=tool_signature(),
        description="",
        handler_module="m",
    )
    with pytest.raises(Exception):  # FrozenInstanceError on dataclass(frozen=True)
        metadata.tool_id = "z.w"  # type: ignore[misc]
