"""A flagged declared dependency is advisory, and it is reported twice.

`dependency-graph-model.md` §Prenodes And Draft Handles: declared prenode
dependencies are curation hints, so a flag on one warns and gates nothing. Two
surfaces carry it, because each covers what the other cannot. The queue is
derived at read time, so it reports a flag raised *after* emission — the case
the emission-time dependency warning can never see. The curation write reports
the flagged dependency the Curator drops, which is the case that leaves no
trace on the minted node: no edge, so no inherited flag and nothing for
`_resolve_dependencies` to warn about.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.navigation import NavigationEngine
from openphysics.service import StoreNavigationView
from openphysics.store import ensure_project


NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


def _seeded(project_root: Path):
    """`A` and `OTHER` stable; one open prenode declaring `A`."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content="x = 1", actor="human", **NODE_FIELDS)
    store.store_node(label="OTHER", description="o", content="w = 4", actor="human", **NODE_FIELDS)
    store.store_prenode(
        label_stem="w", description="draft", content="sketch", dependencies=["A"]
    )
    return store


def _entry(store, handle: str = "draft:W", *, include_resolved: bool = False):
    # The queue has one implementation, in navigation; the store's part is
    # `list_drafts`, which this derives over.
    engine = NavigationEngine(StoreNavigationView(store))
    queue = engine.get_prenode_queue(include_resolved=include_resolved)
    return next(item for item in queue if item.draft_handle == handle)


def _curate(store, *, label: str, dependencies: list[str]):
    return store.store_node(
        label=label, description="product", content="y = 2",
        dependencies=dependencies, draft_handle="draft:W",
        actor="human", override_review=True, **NODE_FIELDS,
    )


def test_the_queue_warns_when_a_dependency_is_flagged_after_emission(project_root: Path) -> None:
    """The whole point of deriving it at read time: emission was clean."""
    store = _seeded(project_root)
    assert _entry(store).warnings == []

    store.flag_node(label="A", reason="bad derivation", actor="human")

    entry = _entry(store)
    assert any("A" in warning and "flagged" in warning for warning in entry.warnings)
    assert entry.dependency_state == "ready", "advisory: the flag must not gate curation"


def test_a_curated_husk_carries_no_queue_warning(project_root: Path) -> None:
    """A husk is already curated; the warning would name work nobody can do."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")
    _curate(store, label="P", dependencies=["OTHER"])
    store.mark_draft_resolved(
        draft_handle="draft:W", resolution_state="resolved", note="curated"
    )

    assert _entry(store, include_resolved=True).warnings == []


def test_the_curation_write_warns_for_a_dropped_flagged_dependency(project_root: Path) -> None:
    """Rewritten away, the flagged material leaves no trace on the node."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = _curate(store, label="P", dependencies=["OTHER"])

    assert any("draft:W" in warning and "A" in warning for warning in result.warnings)
    assert result.node.flagged is False, "no edge to A, so no inherited flag"


def test_the_curation_write_stays_quiet_when_the_dependency_is_carried(project_root: Path) -> None:
    """Carried forward, the node inherits the flag and the dependency warning
    already fires — a second warning would be noise."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = _curate(store, label="P", dependencies=["A"])

    assert not any("declared flagged dependency" in warning for warning in result.warnings)
    assert result.node.flagged is True
    assert result.warnings == ["Stable write depends on flagged node A: bad derivation"]


def test_the_write_warning_speaks_for_the_dropped_dependency_not_the_node(
    project_root: Path,
) -> None:
    """The Curator may drop one flagged dependency and add another. The node is
    then flagged after all, so the warning may only say what the *dropped* one
    does — a claim about the node's own flag state would be false here."""
    store = _seeded(project_root)
    store.store_node(label="C", description="c", content="w = 9", actor="human", **NODE_FIELDS)
    store.flag_node(label="A", reason="bad A", actor="human")
    store.flag_node(label="C", reason="bad C", actor="human")

    result = _curate(store, label="P", dependencies=["OTHER", "C"])

    assert result.node.flagged is True, "it inherited C's flag in this very write"
    dropped = next(w for w in result.warnings if "declared flagged dependency" in w)
    assert "A" in dropped
    assert "inherits no flag" not in dropped


def test_a_batch_curation_reports_one_line_per_affected_node(project_root: Path) -> None:
    """The batch surface renders `per_node_warnings` keyed by label, so the 1:N
    resolution names exactly which products dropped the dependency."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = store.store_nodes_batch(
        [
            {"label": "P1", "description": "p1", "content": "y = 2",
             "dependencies": ["OTHER"], "draft_handle": "draft:W",
             "override_review": True, **NODE_FIELDS},
            {"label": "P2", "description": "p2", "content": "z = 3",
             "dependencies": ["A"], "draft_handle": "draft:W",
             "override_review": True, **NODE_FIELDS},
        ],
        actor="human",
    )

    assert any("declared flagged dependency" in w for w in result.per_node_warnings["P1"])
    assert not any(
        "declared flagged dependency" in w for w in result.per_node_warnings.get("P2", [])
    )


def test_curating_into_an_existing_node_warns_the_same_way(project_root: Path) -> None:
    """A draft may resolve into a node that already exists; that write records a
    resolution target like the create branch, so it owes the same warning."""
    store = _seeded(project_root)
    store.store_node(
        label="P", description="existing", content="y = 2",
        dependencies=["OTHER"], actor="human", **NODE_FIELDS,
    )
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = store.store_node(
        label="P", description="curated", draft_handle="draft:W",
        actor="human", override_review=True, may_update=True,
    )

    assert any("draft:W" in warning and "A" in warning for warning in result.warnings)


def test_a_stable_write_names_the_flagged_dependency_and_its_reason(
    project_root: Path,
) -> None:
    """Pausing is a decision about one upstream node, so the warning has to say
    which of the declared dependencies is flagged and what is wrong with it."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = store.store_node(
        label="P", description="p", content="y = 2",
        dependencies=["A", "OTHER"], actor="human", **NODE_FIELDS,
    )

    assert result.warnings == ["Stable write depends on flagged node A: bad derivation"]


def test_a_prenode_write_names_the_flagged_dependency_and_its_reason(
    project_root: Path,
) -> None:
    """The same loop serves the prenode surface; only the surface word differs."""
    store = _seeded(project_root)
    store.flag_node(label="A", reason="bad derivation", actor="human")

    result = store.store_prenode(
        label_stem="v", description="draft", content="sketch",
        dependencies=["A", "OTHER"],
    )

    assert result.warnings == ["Prenode write depends on flagged node A: bad derivation"]


def test_an_unflagged_dependency_says_nothing_anywhere(project_root: Path) -> None:
    store = _seeded(project_root)

    assert _entry(store).warnings == []
    assert _curate(store, label="P", dependencies=["OTHER"]).warnings == []
