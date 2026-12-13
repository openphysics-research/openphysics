"""The author's three reads name what changed since a lapsed verdict.

Run on a real store through the tools and the real formatters:
``graph.get_prenode``, ``graph.get_prenode_queue`` and
``graph.get_my_prenodes`` each carry the list the Critic's worklist shows.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import openphysics.formatting as formatting
from openphysics.mcp import graph_tools
from openphysics.navigation import NavigationEngine
from openphysics.store import ensure_project

CRITIC = "calculator-critic"


def _emit(store, target, stem: str, content: str, *dependencies: str) -> str:
    result = store.store_prenode(
        label_stem=stem,
        description=f"{stem} description",
        content=content,
        dependencies=list(dependencies),
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    return result.draft.draft_handle


def _judge_and_close(store, target, handle: str) -> None:
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set=CRITIC,
        verdict="NOISSUE",
        feedback="checked",
        round=1,
        target_id=target["id"],
        revision=target["revision"],
    )
    report = store.upsert_communication(
        kind="report",
        role_set=CRITIC,
        target_id=target["id"],
        revision=target["revision"],
        round=1,
        payload={"summary": "round 1 closed"},
    )
    store.close_round_judgments(
        critic_role_set=CRITIC,
        round=1,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )


def _backend(store, target) -> SimpleNamespace:
    return SimpleNamespace(
        store=store,
        navigation=NavigationEngine(store),
        formatting=formatting,
        resolve_active_brief=lambda subagent_session_id=None: (
            {"target_id": target["id"], "role_set": "calculator"},
            None,
            "1",
        ),
    )


def _three_reads(store, target, handle: str) -> tuple[str, str, str]:
    backend = _backend(store, target)
    return (
        graph_tools.graph_get_prenode(backend, label=handle),
        graph_tools.graph_get_prenode_queue(backend),
        graph_tools.graph_get_my_prenodes(backend),
    )


def test_a_moved_dependency_is_named_on_each_of_the_three_reads(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Lapse lines fixture")
    upstream = _emit(store, target, "upstream", "U at LO")
    handle = _emit(store, target, "dependent", "D from U", upstream)
    _judge_and_close(store, target, handle)
    _emit(store, target, "upstream", "U at NLO")

    prenode, queue, mine = _three_reads(store, target, handle)
    assert (
        f"Latest critic verdict ({CRITIC}, round 1): NOISSUE — lapsed: changed "
        f"since: dependency {upstream}"
    ) in prenode.splitlines()
    assert (
        f"  lapsed ({CRITIC} r1): NOISSUE — changed since: dependency {upstream}; "
        "awaits a fresh verdict"
    ) in queue.splitlines()
    assert (
        f"  latest critic verdict ({CRITIC} r1): NOISSUE — lapsed: changed since: "
        f"dependency {upstream}"
    ) in mine.splitlines()


def test_the_prenodes_own_change_names_the_field(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Lapse lines fixture")
    handle = _emit(store, target, "alone", "A at LO")
    _judge_and_close(store, target, handle)
    _emit(store, target, "alone", "A at NLO")

    prenode, queue, mine = _three_reads(store, target, handle)
    assert "NOISSUE — lapsed: changed since: content" in prenode
    assert "NOISSUE — changed since: content; awaits a fresh verdict" in queue
    assert "NOISSUE — lapsed: changed since: content" in mine


def test_a_verdict_that_counts_shows_no_list(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Lapse lines fixture")
    handle = _emit(store, target, "alone", "A at LO")
    _judge_and_close(store, target, handle)

    prenode, queue, mine = _three_reads(store, target, handle)
    assert f"Latest critic verdict ({CRITIC}, round 1): NOISSUE" in prenode.splitlines()
    assert f"  latest critic verdict ({CRITIC} r1): NOISSUE" in mine.splitlines()
    for text in (prenode, queue, mine):
        assert "changed since" not in text
