"""The cluster tools' rendering survives the move to the shared translator.

`cluster_tools` carried the precedent the shared decorator generalizes, and it
caught exactly `NotFoundError`, `ConflictError`, `ValidationError`. Two things
have to hold after the move: the render for those three is unchanged, and the
wider catch-set adds nothing on a cluster call-path — otherwise the widening
would silently turn some other failure into a refusal here.
"""

from __future__ import annotations

import inspect
import re
from types import SimpleNamespace

import pytest

import openphysics.formatting as formatting
import openphysics.errors as errors
import openphysics.mcp.cluster_tools as cluster_tools
import openphysics.store.clusters as store_clusters
from openphysics.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


# What the precedent caught. The shared translator's set is wider.
_PRECEDENT = (NotFoundError, ConflictError, ValidationError)


def _backend(raising: Exception) -> SimpleNamespace:
    class _Store:
        paths = None

        def list_cluster_graph_ids(self):
            raise raising

        def get_cluster_node(self, cluster_id):
            raise raising

        def store_cluster_node(self, **kwargs):
            raise raising

        def delete_cluster_node(self, cluster_id):
            raise raising

    return SimpleNamespace(store=_Store(), formatting=formatting)


@pytest.mark.parametrize("error_class", _PRECEDENT)
@pytest.mark.parametrize(
    "tool_id, call",
    [
        ("cluster.get_index", lambda b: cluster_tools.cluster_get_index(b)),
        (
            "cluster.get_cluster",
            lambda b: cluster_tools.cluster_get_cluster(b, cluster_id="cluster:a"),
        ),
        (
            "cluster.store_cluster",
            lambda b: cluster_tools.cluster_store_cluster(b, cluster_id="cluster:a"),
        ),
        (
            "cluster.delete_cluster",
            lambda b: cluster_tools.cluster_delete_cluster(b, cluster_id="cluster:a"),
        ),
    ],
)
def test_the_precedent_classes_render_exactly_as_before(
    tool_id: str, call, error_class: type[Exception]
) -> None:
    message = "the cluster graph refused this"
    text = call(_backend(error_class(message)))
    # The rendering the `_typed` precedent produced: the tool's own formatter
    # over `{ok: false, errors: [{message}]}`.
    assert text == f"{tool_id} rejected:\n  - {message}"


def test_no_cluster_call_path_raises_a_newly_caught_class() -> None:
    """The widening is inert here — nothing on the path raises the added set.

    Were one reachable, its new envelope would be the intended behavior, but it
    would be a *change* on this surface, so it must be noticed rather than
    absorbed."""
    added = sorted(
        name
        for name, value in vars(errors).items()
        if isinstance(value, type)
        and issubclass(value, errors.OpenPhysicsError)
        and value not in _PRECEDENT
        and value is not errors.ProjectNotInitializedError
    )
    pattern = re.compile(r"\braise\s+(" + "|".join(added) + r")\b")
    for module in (cluster_tools, store_clusters):
        hits = sorted(set(pattern.findall(inspect.getsource(module))))
        assert not hits, (
            f"{module.__name__} now raises {', '.join(hits)}, which the shared "
            "translator catches but the precedent did not — confirm the new "
            "envelope is wanted on the cluster surface"
        )
