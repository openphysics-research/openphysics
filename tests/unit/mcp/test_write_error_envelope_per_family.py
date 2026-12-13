"""One representative domain error per write family reaches the agent rendered.

The contract test proves each write tool wears the translator; this proves what
the agent actually receives — the tool's own formatter over the rejection, not a
traceback and not a bare envelope dump. One family per test, with the error
raised where that family's guards raise it.

The three propagating classes are pinned here too: they must still reach the
harness, since two are project-level signals (a project not initialized, a
database at another schema version) and the third an invariant breach.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import openphysics.formatting as formatting
from openphysics.errors import (
    ConflictError,
    LiteratureTimeoutError,
    NotFoundError,
    ProjectNotInitializedError,
    SchemaVersionMismatchError,
    UnresolvedRoleSetKey,
    ValidationError,
)
from openphysics.mcp import (
    cap_tools,
    comm_tools,
    graph_tools,
    guidance_tools,
    lit_tools,
    setting_tools,
    target_tools,
)


def _raiser(exc: Exception):
    def _raise(*args, **kwargs):
        raise exc

    return _raise


def _async_raiser(exc: Exception):
    async def _raise(*args, **kwargs):
        raise exc

    return _raise


def test_graph_write_conflict_renders_the_rejection() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(
            delete_node=_raiser(
                ConflictError("N is locked, and a locked node is not deleted. It has to be unlocked first.")
            )
        ),
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )

    text = graph_tools.graph_delete_node(backend, label="N")

    assert text == (
        "graph.delete_node rejected:\n"
        "  - N is locked, and a locked node is not deleted. It has to be unlocked first."
    )


def test_target_write_not_found_renders_the_rejection() -> None:
    """The gap the whole-tool decoration closed: `resolve_target` raises before
    the old inner wrapper was ever entered."""
    backend = SimpleNamespace(
        resolve_target=_raiser(NotFoundError("Target not found: Ghost")),
        formatting=formatting,
    )

    text = target_tools.target_transition(backend, label="Ghost", to_state="ready")

    assert text == "target.transition rejected:\n  - Target not found: Ghost"


def test_comm_write_validation_renders_the_rejection() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(insert_relay=_raiser(ValidationError("boom"))),
        is_known_role_set_key=lambda key: True,
        _role_set_is_main=lambda key: True,
        formatting=formatting,
    )

    text = comm_tools.write_relay(
        backend, role_set="orchestrator", payload={"summary": "s"}
    )

    assert text == "comm.write_relay rejected:\n  - boom"


def test_guidance_write_validation_renders_the_rejection() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(propose_guidance_entries=_raiser(ValidationError("no"))),
        formatting=formatting,
    )

    text = guidance_tools.guidance_propose(backend, entries=[{"content": "c"}])

    assert text == "guidance.propose rejected:\n  - no"


def test_setting_whole_batch_validation_renders_the_rejection() -> None:
    """The per-path `rejected` outcomes are a different surface: they report on
    a call that was decided path by path. This is the batch being refused."""
    backend = SimpleNamespace(
        set_config=_raiser(ValidationError("values must be a mapping.")),
        formatting=formatting,
    )

    text = setting_tools.setting_set_config(backend, values={})

    assert text == "setting.set_config rejected:\n  - values must be a mapping."


@pytest.mark.asyncio
async def test_literature_timeout_renders_the_rejection() -> None:
    """`LiteratureTimeoutError` is a domain class of its own; the shared set
    catches the hierarchy, so it lands in the envelope like the rest."""
    literature = SimpleNamespace(
        fetch_both=_async_raiser(LiteratureTimeoutError("INSPIRE took too long."))
    )
    backend = SimpleNamespace(
        capabilities=SimpleNamespace(get=lambda name: literature),
        formatting=formatting,
    )

    text = await lit_tools.lit_fetch_paper(backend, identifier="2601.00001")

    assert text == "lit.fetch_paper rejected:\n  - INSPIRE took too long."


def test_latex_write_conflict_renders_the_rejection() -> None:
    capability = SimpleNamespace(
        new_document=_raiser(ConflictError("papers/draft already exists."))
    )
    backend = SimpleNamespace(
        capabilities=SimpleNamespace(get=lambda name: capability),
        formatting=formatting,
    )

    text = cap_tools.cap_latex_new_document(backend, path="papers/draft")

    assert text == "cap.latex.new_document rejected:\n  - papers/draft already exists."


def test_project_not_initialized_still_reaches_the_harness() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(
            delete_node=_raiser(ProjectNotInitializedError("not a project"))
        ),
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )

    with pytest.raises(ProjectNotInitializedError):
        graph_tools.graph_delete_node(backend, label="N")


def test_schema_version_mismatch_still_reaches_the_harness() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(
            delete_node=_raiser(SchemaVersionMismatchError(3, 5))
        ),
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )

    with pytest.raises(SchemaVersionMismatchError):
        graph_tools.graph_delete_node(backend, label="N")


def test_unresolved_role_set_key_still_reaches_the_harness() -> None:
    backend = SimpleNamespace(
        store=SimpleNamespace(insert_relay=_raiser(UnresolvedRoleSetKey("ghost"))),
        is_known_role_set_key=lambda key: True,
        _role_set_is_main=lambda key: True,
        formatting=formatting,
    )

    with pytest.raises(UnresolvedRoleSetKey):
        comm_tools.write_relay(
            backend, role_set="orchestrator", payload={"summary": "s"}
        )
