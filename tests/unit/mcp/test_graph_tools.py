"""Unit tests for :mod:`openphysics.mcp.graph_tools`."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest

from openphysics.common import DEFAULT_SEARCH_WEIGHTS, DraftHandleRecord
from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.mcp import graph_tools
from openphysics.mcp.registry import collect_registry
from openphysics.project import DEFAULT_CONFIG
from openphysics.store import ensure_project


class _FakeNavigation:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def _record(self, name: str, **kwargs):
        self.calls.append((name, kwargs))

    def get_graph_index(self):
        self._record("get_graph_index")
        return SimpleNamespace(_stub="graph_index")

    def get_node(self, label: str):
        self._record("get_node", label=label)
        return SimpleNamespace(_stub="navnode", label=label)

    def get_context(self, label: str):
        self._record("get_context", label=label)
        return SimpleNamespace(_stub="context", label=label)

    def get_subgraph(self, *, label, direction, depth):
        self._record("get_subgraph", label=label, direction=direction, depth=depth)
        return (["L1", "L2"], ["cycle"])

    def get_frontier(self, *, kind):
        self._record("get_frontier", kind=kind)
        return [SimpleNamespace(label="A", status="provisional", description="x", tags=[])]

    def get_prenode_queue(self, *, include_resolved):
        self._record("get_prenode_queue", include_resolved=include_resolved)
        return []

    def get_neighborhood(self, label: str):
        self._record("get_neighborhood", label=label)
        return SimpleNamespace(_stub="neighborhood")

    def get_chain(self, from_label, to_label):
        self._record("get_chain", from_label=from_label, to_label=to_label)
        return ([SimpleNamespace(label="A"), SimpleNamespace(label="B")], [])

    def grep(self, query, *, base, direction, depth, fields):
        self._record("grep", query=query, base=base, direction=direction, depth=depth, fields=fields)
        return ([], [])


class _FakeSearch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def search_graph(self, *, query, scope, scope_direction, fields, limit):
        self.calls.append(("search_graph", {
            "query": query, "scope": scope, "scope_direction": scope_direction,
            "fields": fields, "limit": limit,
        }))
        return []


class _FakeStore:
    def __init__(self) -> None:
        self.nodes: list[Any] = []
        self.husks: set[str] = set()
        self.judgments: dict[str, list[dict]] = {}
        #: draft handle -> the stable labels it resolved into.
        self.draft_resolutions: dict[str, list[str]] = {}
        self.calls: list[tuple[str, dict]] = []
        #: draft handle -> its curation basis, as the queue tool reads it.
        self.bases: dict[str, str] = {}

    def curation_bases(self, *, draft_handles=None, **_scope):
        return {h: b for h, b in self.bases.items() if h in set(draft_handles or ())}

    def latest_closed_judgments(
        self, draft_handles, *, verdict_threshold=None, lapse_detail=False
    ):
        self.calls.append(("latest_closed_judgments", {
            "draft_handles": list(draft_handles),
            "verdict_threshold": verdict_threshold,
            "lapse_detail": lapse_detail,
        }))
        return dict(self.judgments)

    def list_nodes(self):
        self.calls.append(("list_nodes", {}))
        return list(self.nodes)

    def husk_prenode_labels(self):
        self.calls.append(("husk_prenode_labels", {}))
        return set(self.husks)

    def draft_resolution_labels(self, draft_handle: str):
        self.calls.append(("draft_resolution_labels", {"draft_handle": draft_handle}))
        if draft_handle not in self.draft_resolutions:
            raise NotFoundError(f"Draft handle not found: {draft_handle}")
        return list(self.draft_resolutions[draft_handle])

    def get_node(self, label: str):
        self.calls.append(("get_node", {"label": label}))
        # Return a richer NodeDetail-like object that format_node accepts.
        return SimpleNamespace(_stub="detail", label=label, node=SimpleNamespace(label=label))

    def store_prenode(self, **kwargs):
        self.calls.append(("store_prenode", kwargs))
        return SimpleNamespace(_stub="prenode_write", draft=SimpleNamespace(draft_handle=f"draft:{kwargs['label_stem']}"), node=None, warnings=[])

    def store_node(self, **kwargs):
        self.calls.append(("store_node", kwargs))
        return SimpleNamespace(_stub="node_write", node=SimpleNamespace(label=kwargs["label"]), operation="created", warnings=[])

    def store_nodes_batch(self, nodes):
        self.calls.append(("store_nodes_batch", {"nodes": list(nodes)}))
        return SimpleNamespace(_stub="batch", nodes=[], per_node_warnings={}, warnings=[], per_node_operation={})

    def mark_draft_resolved(self, **kwargs):
        self.calls.append(("mark_draft_resolved", kwargs))
        return SimpleNamespace(_stub="resolved")

    def judge_node(self, **kwargs):
        self.calls.append(("judge_node", kwargs))
        return {
            "judgment_id": "judgment-1",
            "node_label_snapshot": kwargs["label"],
            "verdict": kwargs["verdict"],
            "effects": ["review_pass"],
            "node": SimpleNamespace(label=kwargs["label"], status="provisional"),
        }

    def record_session_artifact(self, **kwargs):
        self.calls.append(("record_session_artifact", kwargs))

    def suggest_next_review_node(self, **kwargs):
        self.calls.append(("suggest_next_review_node", kwargs))
        return {"label": "NEXT", "reviewable": 3}

    def delete_node(self, **kwargs):
        self.calls.append(("delete_node", kwargs))
        return SimpleNamespace(_stub="deleted")

    def delete_prenode(self, **kwargs):
        self.calls.append(("delete_prenode", kwargs))
        return SimpleNamespace(_stub="prenode_deleted")

    def list_my_prenodes(self, **kwargs):
        self.calls.append(("list_my_prenodes", kwargs))
        return []

    def flag_node(self, **kwargs):
        self.calls.append(("flag_node", kwargs))
        return SimpleNamespace(_stub="flagged", node=SimpleNamespace(label=kwargs["label"], flagged=kwargs["flagged"]))

    def list_flag_tips(self):
        self.calls.append(("list_flag_tips", {}))
        return []


class _FakeFormatting:
    """Each formatter records the value it received and returns a sentinel string."""

    def __init__(self) -> None:
        self.invocations: list[tuple[str, tuple, dict]] = []

    def _make(self, name: str):
        def formatter(*args, **kwargs):
            self.invocations.append((name, args, kwargs))
            return f"<formatted:{name}>"
        return formatter

    def __getattr__(self, item: str):
        return self._make(item)


#: Target references the fake backend resolves, ref -> internal id. Anything
#: else raises, the way the real chokepoint does.
_KNOWN_TARGETS = {"Alpha target": "target-a1", "target-a1": "target-a1"}


def _resolve_target(ref: str) -> str:
    if ref not in _KNOWN_TARGETS:
        raise NotFoundError(f"No target with label {ref!r}.")
    return _KNOWN_TARGETS[ref]


def _no_authority(*args):
    return False


def _backend(*, active_brief: dict | None = None, report: dict | None = None) -> SimpleNamespace:
    """A backend stub with no active brief by default.

    Every graph mutation asks whether this dispatch has already filed its report
    before it writes; with no binding there is nothing to guard, which is the
    shape these tests exercise. ``active_brief``/``report`` set the guarded one.
    """
    return SimpleNamespace(
        prenode_authority=lambda: _no_authority,
        live_brief_write=lambda brief: nullcontext(SimpleNamespace(execute=lambda sql: None)),
        navigation=_FakeNavigation(),
        search=_FakeSearch(),
        store=_FakeStore(),
        formatting=_FakeFormatting(),
        resolve_target=_resolve_target,
        resolve_active_brief=lambda session_id: (
            None if active_brief is None else (active_brief, "sess-1", "1")
        ),
        _report_for_brief=lambda brief: report,
    )


def test_graph_get_node_calls_store_not_navigation_so_annotations_survive() -> None:
    """`graph.get_node` must call ``store.get_node`` to preserve annotations
    per ``daemon-api-contract.md:331``; ``navigation.get_node`` strips them."""

    backend = _backend()
    text = graph_tools.graph_get_node(backend, label="NODE")
    assert text == "<formatted:format_node>"
    assert backend.store.calls[-1] == ("get_node", {"label": "NODE"})
    # navigation must not have been consulted for get_node.
    assert all(name != "get_node" for name, _ in backend.navigation.calls)


def test_graph_get_prenode_queue_batches_judgments_into_formatter() -> None:
    """The queue read batch-fetches the entries' latest closed judgments and
    hands the side-map to the formatter."""
    backend = _backend()
    entries = [
        SimpleNamespace(draft_handle="draft:A"),
        SimpleNamespace(draft_handle="draft:B"),
    ]
    backend.navigation.get_prenode_queue = lambda *, include_resolved: entries
    backend.store.judgments = {"draft:A": [{"verdict": "SERIOUS", "approved": False}]}

    graph_tools.graph_get_prenode_queue(backend)

    name, call_kwargs = backend.store.calls[-1]
    assert name == "latest_closed_judgments"
    assert call_kwargs["draft_handles"] == ["draft:A", "draft:B"]
    fmt_name, args, kwargs = backend.formatting.invocations[-1]
    assert fmt_name == "format_prenode_queue"
    assert args == (entries,)
    assert kwargs["judgments"] == {"draft:A": [{"verdict": "SERIOUS", "approved": False}]}


def test_the_queue_hands_the_formatter_the_handles_curated_with_review_off() -> None:
    """The tag is the store's basis: the tool passes the handles whose basis is
    ``review_off``, and no formatter derives one."""
    backend = _backend()
    entries = [
        SimpleNamespace(draft_handle="draft:A"),
        SimpleNamespace(draft_handle="draft:B"),
        SimpleNamespace(draft_handle="draft:C"),
    ]
    backend.navigation.get_prenode_queue = lambda *, include_resolved: entries
    backend.store.bases = {"draft:A": "review_off", "draft:B": "approved"}

    graph_tools.graph_get_prenode_queue(backend)

    _, _, kwargs = backend.formatting.invocations[-1]
    assert kwargs["review_off"] == {"draft:A"}


def _draft_handle_record() -> DraftHandleRecord:
    return DraftHandleRecord(
        draft_handle="draft:A",
        resolution_state="open",
        resolution_note=None,
        created_at="2026-07-02T10:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label="draft:A",
    )


def test_graph_get_prenode_attaches_the_latest_closed_judgment() -> None:
    backend = _backend()
    record = _draft_handle_record()
    backend.store.get_prenode = lambda label: record
    backend.store.judgments = {"draft:A": [{"verdict": "SERIOUS", "approved": False}]}

    graph_tools.graph_get_prenode(backend, label="draft:A")

    fmt_name, args, kwargs = backend.formatting.invocations[-1]
    assert fmt_name == "format_prenode"
    assert args == (record,)
    assert kwargs["judgments"] == [{"verdict": "SERIOUS", "approved": False}]


def test_graph_get_node_refuses_a_draft_handle_and_fetches_no_judgments() -> None:
    """The stable-node read no longer serves the draft address space —
    ``graph.get_prenode`` does."""
    backend = _backend()
    backend.store.get_node = lambda label: _draft_handle_record()

    with pytest.raises(NotFoundError):
        graph_tools.graph_get_node(backend, label="draft:A")
    assert all(name != "latest_closed_judgments" for name, _ in backend.store.calls)

    # A stable-node read (the fake's default NodeDetail-like result) renders
    # straight through, with no judgment side-map.
    backend = _backend()
    graph_tools.graph_get_node(backend, label="NODE")
    assert all(name != "latest_closed_judgments" for name, _ in backend.store.calls)
    _fmt_name, _args, kwargs = backend.formatting.invocations[-1]
    assert kwargs == {}


def test_graph_get_index_routes_through_navigation() -> None:
    backend = _backend()
    graph_tools.graph_get_index(backend)
    assert backend.navigation.calls == [("get_graph_index", {})]


def test_graph_get_subgraph_unpacks_lines_and_cycle_warnings() -> None:
    backend = _backend()
    graph_tools.graph_get_subgraph(backend, label="A", direction="upstream", depth=2)
    name, args, kwargs = backend.formatting.invocations[-1]
    assert name == "format_subgraph"
    assert args == (["L1", "L2"],)
    # The request travels with the result so the header can state it; the
    # per-line description cap is read at this layer, like the nodes-by-status
    # page size.
    assert kwargs == {
        "label": "A",
        "direction": "upstream",
        "cycle_warnings": ["cycle"],
        "description_cap": DEFAULT_CONFIG["summaries"][
            "subgraph_description_display_cap"
        ],
    }


def test_graph_get_subgraph_description_cap_comes_from_config() -> None:
    backend = _backend()
    backend.store.load_config = lambda: {
        "summaries": {"subgraph_description_display_cap": 40}
    }
    graph_tools.graph_get_subgraph(backend, label="A", direction="upstream")
    _name, _args, kwargs = backend.formatting.invocations[-1]
    assert kwargs["description_cap"] == 40


def test_graph_get_frontier_passes_kind_through_formatter() -> None:
    backend = _backend()
    graph_tools.graph_get_frontier(backend, kind="verification")
    name, args, kwargs = backend.formatting.invocations[-1]
    assert name == "format_frontier"
    # format_frontier(kind, entries) — positional.
    assert args[0] == "verification"


def test_graph_get_frontier_signature_kind_enum_matches_contract() -> None:
    """``graph.get_frontier``'s ``kind`` parameter is a closed enum of the five
    kinds in ``daemon-api-contract.md:334`` — including ``pending_closure``."""

    sig = collect_registry([graph_tools])["graph.get_frontier"][0].signature
    assert get_args(sig.parameters["kind"].annotation) == (
        "leaves",
        "roots",
        "verification",
        "pending_closure",
        "review_blockers",
    )


def test_graph_get_nodes_by_status_filters_drafts_when_no_status_provided() -> None:
    backend = _backend()
    backend.store.nodes = [
        SimpleNamespace(label="A", status="provisional", flagged=False, flag_reason=None,
                        description="x", tags=[], created_at="t", updated_at="t"),
        SimpleNamespace(label="draft:B", status="prenode", flagged=False, flag_reason=None,
                        description="y", tags=[], created_at="t", updated_at="t"),
    ]
    graph_tools.graph_get_nodes_by_status(backend)
    name, args, _kwargs = backend.formatting.invocations[-1]
    assert name == "format_graph_get_nodes_by_status"
    labels = {row["label"] for row in args[0]}
    assert labels == {"A"}


def test_graph_get_nodes_by_status_status_enum_admits_stable_statuses_only() -> None:
    """``status`` is narrowed to the stable lifecycle: ``prenode`` is not an
    accepted member, so the schema boundary refuses it before the handler runs.

    The pin matters because the in-repo suites call handlers directly, bypassing
    that boundary — the accepted set is only visible in the signature.
    """

    sig = collect_registry([graph_tools])["graph.get_nodes_by_status"][0].signature
    status = sig.parameters["status"].annotation
    literal, none_type = get_args(status)
    assert none_type is type(None)
    assert get_args(literal) == ("provisional", "verified", "locked")


def test_graph_get_nodes_by_status_never_lists_prenodes() -> None:
    """Whatever reaches the handler, prenode rows stay out of the render."""
    backend = _backend()
    backend.store.nodes = [
        SimpleNamespace(label="A", status="provisional", flagged=False, flag_reason=None,
                        description="x", tags=[], created_at="t", updated_at="t"),
        SimpleNamespace(label="draft:B", status="prenode", flagged=False, flag_reason=None,
                        description="y", tags=[], created_at="t", updated_at="t"),
    ]
    graph_tools.graph_get_nodes_by_status(backend, status="provisional")
    name, args, _kwargs = backend.formatting.invocations[-1]
    assert name == "format_graph_get_nodes_by_status"
    assert {row["label"] for row in args[0]} == {"A"}
    assert all(name != "husk_prenode_labels" for name, _ in backend.store.calls)


def _stable(label: str, *, target_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        label=label, status="provisional", flagged=False, flag_reason=None,
        description="x", tags=[], created_at="t", updated_at="t",
        target_id=target_id,
    )


def test_graph_get_nodes_by_status_serves_one_page_with_the_full_total() -> None:
    """The page the formatter renders is a slice; the total it states is the
    whole filtered set, so the render can point at the next call."""
    backend = _backend()
    backend.store.nodes = [_stable(f"N{index:03d}") for index in range(120)]

    graph_tools.graph_get_nodes_by_status(backend)

    _name, args, kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == [f"N{index:03d}" for index in range(50)]
    assert kwargs["total"] == 120
    assert kwargs["offset"] == 0


def test_graph_get_nodes_by_status_offset_starts_the_page() -> None:
    backend = _backend()
    backend.store.nodes = [_stable(f"N{index:03d}") for index in range(120)]

    graph_tools.graph_get_nodes_by_status(backend, offset=50)

    _name, args, kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == [
        f"N{index:03d}" for index in range(50, 100)
    ]
    assert kwargs["total"] == 120
    assert kwargs["offset"] == 50


def test_graph_get_nodes_by_status_page_size_comes_from_config() -> None:
    backend = _backend()
    backend.store.nodes = [_stable(f"N{index:03d}") for index in range(120)]
    backend.store.load_config = lambda: {"summaries": {"nodes_by_status_page_size": 10}}

    graph_tools.graph_get_nodes_by_status(backend)

    _name, args, _kwargs = backend.formatting.invocations[-1]
    assert len(args[0]) == 10


def test_graph_get_nodes_by_status_pages_the_flagged_filter_identically() -> None:
    backend = _backend()
    flagged = [_stable(f"F{index:03d}") for index in range(60)]
    for node in flagged:
        node.flagged = True
    backend.store.nodes = [*flagged, *(_stable(f"N{index:03d}") for index in range(20))]

    graph_tools.graph_get_nodes_by_status(backend, flagged=True, offset=50)

    _name, args, kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == [
        f"F{index:03d}" for index in range(50, 60)
    ]
    assert kwargs["total"] == 60
    assert kwargs["flagged"] is True


def test_graph_get_nodes_by_status_target_filter_accepts_a_label_or_an_id() -> None:
    backend = _backend()
    backend.store.nodes = [
        _stable("A", target_id="target-a1"),
        _stable("B", target_id="target-b2"),
        _stable("C"),
    ]

    for reference in ("Alpha target", "target-a1"):
        graph_tools.graph_get_nodes_by_status(backend, target=reference)
        _name, args, kwargs = backend.formatting.invocations[-1]
        assert [row["label"] for row in args[0]] == ["A"]
        assert kwargs["target"] == reference


def test_graph_get_nodes_by_status_from_draft_filter_takes_the_resolved_set() -> None:
    backend = _backend()
    backend.store.nodes = [_stable("A"), _stable("B"), _stable("C")]
    backend.store.draft_resolutions = {"draft:D": ["A", "C"]}

    graph_tools.graph_get_nodes_by_status(backend, from_draft="draft:D")

    _name, args, kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == ["A", "C"]
    assert kwargs["from_draft"] == "draft:D"


def test_graph_get_nodes_by_status_new_filters_compose_with_status_and_flag() -> None:
    backend = _backend()
    keep = _stable("A", target_id="target-a1")
    keep.flagged = True
    other_status = _stable("B", target_id="target-a1")
    other_status.status = "verified"
    unflagged = _stable("C", target_id="target-a1")
    off_target = _stable("D", target_id="target-b2")
    off_target.flagged = True
    backend.store.nodes = [keep, other_status, unflagged, off_target]
    backend.store.draft_resolutions = {"draft:D": ["A", "B", "D"]}

    graph_tools.graph_get_nodes_by_status(
        backend,
        status="provisional",
        flagged=True,
        target="target-a1",
        from_draft="draft:D",
    )

    _name, args, _kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == ["A"]


def test_graph_get_nodes_by_status_pages_the_new_filters_identically() -> None:
    """Paging is applied after every filter, so the offset walks the filtered
    set rather than the whole graph."""
    backend = _backend()
    on_target = [_stable(f"T{index:03d}", target_id="target-a1") for index in range(60)]
    backend.store.nodes = [
        *on_target,
        *(_stable(f"N{index:03d}", target_id="target-b2") for index in range(40)),
    ]

    graph_tools.graph_get_nodes_by_status(backend, target="target-a1", offset=50)

    _name, args, kwargs = backend.formatting.invocations[-1]
    assert [row["label"] for row in args[0]] == [
        f"T{index:03d}" for index in range(50, 60)
    ]
    assert kwargs["total"] == 60
    assert kwargs["offset"] == 50


def test_graph_get_nodes_by_status_refuses_an_unknown_target_or_draft() -> None:
    """An unknown reference is a typed refusal, not an empty page that reads
    like a target which produced nothing."""
    backend = _backend()
    backend.store.nodes = [_stable("A", target_id="target-a1")]

    with pytest.raises(NotFoundError, match="Ghost target"):
        graph_tools.graph_get_nodes_by_status(backend, target="Ghost target")
    with pytest.raises(NotFoundError, match="draft:GHOST"):
        graph_tools.graph_get_nodes_by_status(backend, from_draft="draft:GHOST")


def test_graph_get_nodes_by_status_rejects_a_negative_offset() -> None:
    backend = _backend()
    with pytest.raises(ValidationError, match="offset"):
        graph_tools.graph_get_nodes_by_status(backend, offset=-1)


def test_graph_get_recent_rejects_invalid_sort_by() -> None:
    backend = _backend()
    with pytest.raises(ValidationError, match="sort_by"):
        graph_tools.graph_get_recent(backend, sort_by="bogus")


def test_graph_search_routes_through_search_component() -> None:
    backend = _backend()
    graph_tools.graph_search(
        backend, query="higgs", scope="upstream", scope_direction="upstream", limit=5
    )
    # The tool fetches unsliced (limit=None) and slices itself so the render
    # can carry the pre-limit total; the caller's limit governs the slice.
    assert backend.search.calls[-1] == (
        "search_graph",
        {"query": "higgs", "scope": "upstream", "scope_direction": "upstream",
         "fields": None, "limit": None},
    )


def test_graph_search_fields_enum_covers_every_weighted_field() -> None:
    annotation = graph_tools.graph_search.__mcp_metadata__.signature.parameters[
        "fields"
    ].annotation
    element = get_args(get_args(annotation)[0])[0]
    assert set(get_args(element)) == set(DEFAULT_SEARCH_WEIGHTS)


def test_graph_search_forwards_a_non_default_field_selection() -> None:
    backend = _backend()
    graph_tools.graph_search(
        backend, query="lambda", fields=["variables_introduced", "content"]
    )
    assert backend.search.calls[-1][1]["fields"] == [
        "variables_introduced",
        "content",
    ]


def test_graph_grep_defaults_to_upstream_and_routes_through_navigation() -> None:
    backend = _backend()
    text = graph_tools.graph_grep(backend, query="Lambda", base="NODE")
    assert text == "<formatted:format_grep_matches>"
    assert backend.navigation.calls[-1] == (
        "grep",
        {"query": "Lambda", "base": "NODE", "direction": "upstream",
         "depth": None, "fields": None},
    )


def test_graph_grep_passes_downstream_and_depth_through() -> None:
    backend = _backend()
    graph_tools.graph_grep(backend, query="x", base="NODE", direction="downstream", depth=2)
    _name, kwargs = backend.navigation.calls[-1]
    assert kwargs["direction"] == "downstream"
    assert kwargs["depth"] == 2


def test_graph_store_nodes_batch_rejects_notes_field_per_human_only_rule() -> None:
    backend = _backend()
    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[{"label": "A", "content": "x", "notes": "secret"}],
    )
    assert text == "<formatted:format_store_nodes_batch>"
    name, args, _ = backend.formatting.invocations[-1]
    assert name == "format_store_nodes_batch"
    assert args[0]["ok"] is False
    assert "notes are human-only" in args[0]["errors"][0]["message"]


def test_graph_store_nodes_batch_names_a_near_miss_key_instead_of_raising_typeerror() -> None:
    """Items are splatted into the store writer, so an unknown key used to
    escape as a raw ``TypeError`` — outside the envelope's ``OpenPhysicsError``
    hierarchy and therefore outside the agent's error render. The per-item check
    turns it into a typed refusal naming the item's position and what the
    surface accepts."""
    backend = _backend()
    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[
            {"label": "A", "content": "x", "variables_introduced": []},
            {"label": "B", "content": "y", "variables": []},
        ],
    )
    assert text == "<formatted:format_store_nodes_batch>"
    name, args, _ = backend.formatting.invocations[-1]
    assert name == "format_store_nodes_batch"
    assert args[0]["ok"] is False
    message = args[0]["errors"][0]["message"]
    assert "nodes[1]" in message
    assert "'variables'" in message
    assert "'variables_introduced'" in message
    # The shape check runs before the splat, so nothing reached the store.
    assert [call for call in backend.store.calls if call[0] == "store_nodes_batch"] == []


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("dependencies", 5, "dependencies must be a list of strings."),
        ("status", [1, 2], "status must be a string."),
    ],
)
def test_graph_store_nodes_batch_reports_a_malformed_value_without_raising(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """A malformed value on a known field is a per-item outcome, not an escape.

    The keys-only check upstream passes these fields through, and the writer
    iterates or hashes them — so an off-type value used to leave as a raw
    ``TypeError``: outside the ``OpenPhysicsError`` hierarchy the envelope
    catches, and therefore outside the rendered report the agent reads. Run
    against a real store and the real formatter, because the claim is about what
    the agent actually sees."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )

    def _item(label: str, **extra: Any) -> dict[str, Any]:
        return {
            "label": label,
            "description": "d",
            "content": f"$ {label} $",
            "variables_introduced": [],
            "variables_used": [],
            "assumptions": [],
            **extra,
        }

    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[
            _item("SOUND_ITEM"),
            _item("MALFORMED_ITEM", **{field: value}),
            _item("DEPENDENT_ITEM", dependencies=["MALFORMED_ITEM"]),
        ],
    )

    assert f"nodes[1] (MALFORMED_ITEM) failed: {reason}" in text
    assert (
        "nodes[2] (DEPENDENT_ITEM) skipped: depends on failed item MALFORMED_ITEM."
        in text
    )
    # The sound item survived the malformed one, in the graph and in the render.
    assert "Stored SOUND_ITEM [provisional]" in text
    assert store.get_node("SOUND_ITEM").node is not None


def test_graph_store_nodes_batch_requires_a_label_per_item() -> None:
    """``label`` is the one parameter ``store_node`` cannot default; without it
    the splat is a ``TypeError`` for a missing keyword-only argument."""
    backend = _backend()
    graph_tools.graph_store_nodes_batch(backend, nodes=[{"content": "x"}])
    _name, args, _ = backend.formatting.invocations[-1]
    assert args[0]["ok"] is False
    assert "nodes[0]" in args[0]["errors"][0]["message"]
    assert "label" in args[0]["errors"][0]["message"]


def test_graph_flag_node_routes_the_verdict_through_judge_with_incidental_origin() -> None:
    """`graph.flag_node` is `graph.judge_node`'s shape over the same store
    derivation; `origin='incidental'` is the whole difference."""
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: None
    text = graph_tools.graph_flag_node(
        backend, label="A", verdict="WARNING", feedback="sign slip in step 2"
    )
    assert text == "<formatted:format_flag_node>"
    name, kwargs = backend.store.calls[-1]
    assert name == "judge_node"
    assert kwargs["origin"] == "incidental"
    assert kwargs["label"] == "A"
    assert kwargs["verdict"] == "WARNING"
    assert kwargs["feedback"] == "sign slip in step 2"
    assert kwargs["suggested_diff"] is None


def test_graph_flag_node_briefed_stamps_role_set_so_the_flag_names_its_raiser() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "calculator"},
        "sub-123",
        "1",
    )
    graph_tools.graph_flag_node(
        backend, label="A", verdict="SERIOUS", feedback="assumption is stale"
    )
    _name, kwargs = backend.store.calls[-1]
    assert kwargs["role_set"] == "calculator"
    assert kwargs["session_id"] == "sub-123"


def test_graph_flag_node_records_no_judgment_artifact_or_review_suggestion() -> None:
    """An incidental flag is not a review deliverable: it drains into no
    report artifact list and asks for no next review node."""
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "calculator"},
        "sub-123",
        "1",
    )
    graph_tools.graph_flag_node(
        backend, label="A", verdict="WARNING", feedback="wrong"
    )
    assert all(call[0] != "record_session_artifact" for call in backend.store.calls)
    assert all(call[0] != "suggest_next_review_node" for call in backend.store.calls)


def test_graph_flag_node_rejects_unknown_verdict_through_the_flag_formatter() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: None

    def _reject(**kwargs):
        raise ValidationError("verdict must be one of ['FATAL', ...].")

    backend.store.judge_node = _reject
    text = graph_tools.graph_flag_node(
        backend, label="A", verdict="BOGUS", feedback="x"
    )
    assert text == "<formatted:format_flag_node>"
    name, args, _ = backend.formatting.invocations[-1]
    assert name == "format_flag_node"
    assert args[0]["ok"] is False
    assert "verdict" in args[0]["errors"][0]["message"]


def test_graph_unflag_node_clears_the_flag_through_the_store_primitive() -> None:
    backend = _backend()
    text = graph_tools.graph_unflag_node(backend, label="A", flag_token="shown")
    assert text == "<formatted:format_unflag_node>"
    name, kwargs = backend.store.calls[-1]
    assert name == "flag_node"
    assert kwargs == {"label": "A", "flagged": False, "flag_token": "shown"}


def test_graph_unflag_node_wears_the_envelope_when_the_gate_refuses() -> None:
    """The clearing gate lives in the store (`auto_flag_clearing`); the tool
    renders its refusal through the unflag formatter rather than raising."""
    backend = _backend()

    def _refuse(**kwargs):
        raise ConflictError("Agent flag clearing is disabled for this project.")

    backend.store.flag_node = _refuse
    text = graph_tools.graph_unflag_node(backend, label="A")
    assert text == "<formatted:format_unflag_node>"
    name, args, _ = backend.formatting.invocations[-1]
    assert name == "format_unflag_node"
    assert args[0]["ok"] is False
    assert "flag clearing is disabled" in args[0]["errors"][0]["message"]


def test_graph_get_flag_tips_routes_through_store() -> None:
    backend = _backend()
    text = graph_tools.graph_get_flag_tips(backend)
    assert text == "<formatted:format_flag_tips>"
    assert backend.store.calls[-1] == ("list_flag_tips", {})


def test_graph_get_nodes_batches_reads_and_soft_fails_missing() -> None:
    from openphysics.errors import NotFoundError

    backend = _backend()
    known = {"A", "B"}

    def get_node(label):
        backend.store.calls.append(("get_node", {"label": label}))
        if label not in known:
            raise NotFoundError(f"Node not found: {label}")
        return SimpleNamespace(_stub="detail", label=label, node=SimpleNamespace(label=label))

    backend.store.get_node = get_node
    text = graph_tools.graph_get_nodes(backend, labels=["A", "GHOST", "B"])
    # Both resolvable labels render; the bad one degrades to its error line.
    assert text.count("<formatted:format_node>") == 2
    assert "Node not found: GHOST" in text
    read_labels = [kwargs["label"] for name, kwargs in backend.store.calls if name == "get_node"]
    assert read_labels == ["A", "GHOST", "B"]


def test_graph_get_nodes_soft_fails_a_draft_handle_and_rejects_empty() -> None:
    """A draft handle in the batch degrades to its error line like any other
    unresolvable label; the prenode read is ``graph.get_prenode``."""
    backend = _backend()
    backend.store.get_node = lambda label: _draft_handle_record()
    text = graph_tools.graph_get_nodes(backend, labels=["draft:A"])
    assert "Stable node not found: draft:A" in text
    assert "<formatted:format_node>" not in text
    assert all(name != "latest_closed_judgments" for name, _ in backend.store.calls)
    with pytest.raises(ValidationError):
        graph_tools.graph_get_nodes(backend, labels=[])


def test_graph_store_prenodes_batch_shares_brief_and_records_artifacts() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "calculator", "target_id": "t-1", "revision": 2},
        "sub-9",
        "1",
    )
    text = graph_tools.graph_store_prenodes_batch(
        backend,
        prenodes=[
            {"label_stem": "a", "description": "da", "content": "ca"},
            {"label_stem": "b", "description": "db", "content": "cb", "dependencies": ["draft:A"]},
        ],
    )
    assert text == "<formatted:format_store_prenodes_batch>"
    stores = [call for call in backend.store.calls if call[0] == "store_prenode"]
    assert len(stores) == 2
    assert all(
        kwargs["target"] == "t-1" and kwargs["revision"] == 2 and kwargs["role_set"] == "calculator"
        for _, kwargs in stores
    )
    artifacts = [call for call in backend.store.calls if call[0] == "record_session_artifact"]
    assert [call[1]["artifact_ref"] for call in artifacts] == ["draft:a", "draft:b"]
    assert all(call[1]["subagent_session_id"] == "sub-9" for call in artifacts)


def test_graph_store_prenodes_batch_rejects_bad_items() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: None
    for bad in (
        [],
        [{"label_stem": "x", "description": "d"}],
        [{"label_stem": "x", "description": "d", "content": "c", "notes": "n"}],
    ):
        text = graph_tools.graph_store_prenodes_batch(backend, prenodes=bad)
        assert text == "<formatted:format_store_prenodes_batch>"
        name, args, _ = backend.formatting.invocations[-1]
        assert name == "format_store_prenodes_batch"
        assert args[0]["ok"] is False
        assert args[0]["errors"][0]["message"]
    # Nothing reached the store on any of the three rejections.
    assert not [call for call in backend.store.calls if call[0] == "store_prenode"]


def test_graph_store_prenodes_batch_names_what_it_already_stored(project_root: Path) -> None:
    """Items commit one at a time, so a failure mid-batch leaves the items before
    it written. The refusal names those handles, in order, so the caller
    resubmits the tail instead of re-emitting handles that already exist. Run
    against a real store: the claim is about what survived in the graph."""
    store = ensure_project(project_root)
    target = store.target_create(
        label="Batch goal", deliverables=["a deliverable"], actor="human"
    )
    # The harness-injected binding a `comm.get_brief` call makes: a session row
    # bound to an open brief, which the prenode's change row is attributed to.
    brief = store.upsert_communication(
        kind="brief", target_id=target["id"], revision=0, round=0,
        role_set="calculator", payload={"instructions": "emit three"},
    )
    store.bind_active_brief(session_id="sub-1", brief_id=brief["id"], staffing_snapshot="[]")
    backend = SimpleNamespace(
        store=store,
        formatting=_FakeFormatting(),
        prenode_authority=lambda: _no_authority,
        live_brief_write=lambda brief: store.atomic_write_batch(),
        resolve_active_brief=lambda subagent_session_id=None: (brief, "sub-1", "1"),
        _report_for_brief=lambda brief: None,
    )
    text = graph_tools.graph_store_prenodes_batch(
        backend,
        prenodes=[
            {"label_stem": "P_FIRST", "description": "d1", "content": "c1"},
            {
                # An unresolvable dependency: the store refuses this item.
                "label_stem": "P_SECOND",
                "description": "d2",
                "content": "c2",
                "dependencies": ["NO_SUCH_NODE"],
            },
            {"label_stem": "P_THIRD", "description": "d3", "content": "c3"},
        ],
    )
    assert text == "<formatted:format_store_prenodes_batch>"
    name, args, _ = backend.formatting.invocations[-1]
    assert name == "format_store_prenodes_batch"
    assert args[0]["ok"] is False
    message = args[0]["errors"][0]["message"]
    assert "Stable dependency not found: NO_SUCH_NODE" in message
    assert "Already stored: draft:P_FIRST." in message
    # The handle the refusal named is really in the graph; the tail is not.
    assert store.get_node("draft:P_FIRST").draft_handle == "draft:P_FIRST"
    for absent in ("draft:P_SECOND", "draft:P_THIRD"):
        with pytest.raises(NotFoundError):
            store.get_node(absent)


def test_graph_get_contexts_batches_reads_and_soft_fails_missing() -> None:
    from openphysics.errors import NotFoundError

    backend = _backend()
    calls: list[str] = []

    def get_context(label):
        calls.append(label)
        if label == "GHOST":
            raise NotFoundError(f"Node not found: {label}")
        return SimpleNamespace(_stub="ctx", label=label)

    backend.navigation.get_context = get_context
    text = graph_tools.graph_get_contexts(backend, labels=["A", "GHOST", "B"])
    assert calls == ["A", "GHOST", "B"]
    assert text.count("<formatted:format_context>") == 2
    assert "Node not found: GHOST" in text
    with pytest.raises(ValidationError):
        graph_tools.graph_get_contexts(backend, labels=[])


def test_graph_delete_prenode_passes_the_briefs_target_as_owner_scope() -> None:
    """Ownership is the brief's target; the per-dispatch bucket (the B4 key
    store_prenode records under: the brief-binding id, else the injected
    subagent id) rides along for the targetless fallback. The caller's note
    reaches the store."""
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "calculator", "target_id": "t-1", "revision": 1},
        "sub-9",
        "1",
    )
    text = graph_tools.graph_delete_prenode(backend, label="draft:DEAD", note="dead branch")
    assert text == "<formatted:format_delete_prenode>"
    (call,) = [c for c in backend.store.calls if c[0] == "delete_prenode"]
    assert call[1] == {
        "draft_handle": "draft:DEAD",
        "session_key": "sub-9",
        "target_id": "t-1",
        "brief": backend.resolve_active_brief()[0],
        "carries_loop": _no_authority,
        "note": "dead branch",
    }

    # No brief: no target to own by, and the key falls back to the injected id.
    backend2 = _backend()
    backend2.resolve_active_brief = lambda subagent_session_id=None: None
    graph_tools.graph_delete_prenode(backend2, label="draft:DEAD", subagent_session_id="inj-3")
    (call2,) = [c for c in backend2.store.calls if c[0] == "delete_prenode"]
    assert call2[1]["session_key"] == "inj-3"
    assert call2[1]["target_id"] is None
    assert call2[1]["note"] is None


def test_graph_get_my_prenodes_lists_the_target_with_its_verdicts() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "calculator", "target_id": "t-1", "revision": 1},
        "sub-9",
        "1",
    )
    backend.store.judgments = {"draft:ALPHA": [{"verdict": "SERIOUS", "approved": False}]}
    backend.store.list_my_prenodes = lambda **kwargs: (
        backend.store.calls.append(("list_my_prenodes", kwargs))
        or [SimpleNamespace(draft_handle="draft:ALPHA")]
    )
    text = graph_tools.graph_get_my_prenodes(backend)
    assert text == "<formatted:format_my_prenodes>"
    (call,) = [c for c in backend.store.calls if c[0] == "list_my_prenodes"]
    assert call[1] == {"session_key": "sub-9", "target_id": "t-1"}
    (judged,) = [c for c in backend.store.calls if c[0] == "latest_closed_judgments"]
    assert judged[1]["draft_handles"] == ["draft:ALPHA"]
    _, _, kwargs = backend.formatting.invocations[-1]
    assert kwargs["judgments"] == {"draft:ALPHA": [{"verdict": "SERIOUS", "approved": False}]}


def test_graph_judge_node_briefless_records_no_role_set_or_artifact() -> None:
    """Without an active brief the judgment lands with no role_set and no
    session-artifact record; the Layer-1 binding id doubles as the session
    stamp only when a brief binds the dispatch."""
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: None
    text = graph_tools.graph_judge_node(
        backend, label="NODE", verdict="NOISSUE", feedback="checks out"
    )
    assert text == "<formatted:format_judge_node>"
    judge_calls = [call for call in backend.store.calls if call[0] == "judge_node"]
    assert judge_calls[0][1]["role_set"] is None
    assert judge_calls[0][1]["session_id"] is None
    assert all(call[0] != "record_session_artifact" for call in backend.store.calls)
    # The advisory continuation is still computed (untailored: no session key).
    suggest_calls = [call for call in backend.store.calls if call[0] == "suggest_next_review_node"]
    assert suggest_calls == [("suggest_next_review_node", {"session_key": None})]


def test_graph_judge_node_briefed_stamps_role_set_and_records_artifact() -> None:
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {"id": "brief-1", "role_set": "reviewer"},
        "sub-123",
        "1",
    )
    graph_tools.graph_judge_node(
        backend, label="NODE", verdict="WARNING", feedback="step 3 sign error"
    )
    judge_calls = [call for call in backend.store.calls if call[0] == "judge_node"]
    assert judge_calls[0][1]["role_set"] == "reviewer"
    assert judge_calls[0][1]["session_id"] == "sub-123"
    artifact_calls = [call for call in backend.store.calls if call[0] == "record_session_artifact"]
    assert artifact_calls == [
        (
            "record_session_artifact",
            {
                "subagent_session_id": "sub-123",
                "artifact_kind": "judgment",
                "artifact_ref": "judgment-1",
            },
        )
    ]
    # The suggestion is tailored to the calling dispatch and computed after
    # the artifact record, so the fresh judgment is in its recency set.
    order = [call[0] for call in backend.store.calls]
    assert order.index("record_session_artifact") < order.index("suggest_next_review_node")
    suggest_calls = [call for call in backend.store.calls if call[0] == "suggest_next_review_node"]
    assert suggest_calls == [("suggest_next_review_node", {"session_key": "sub-123"})]


def test_graph_tools_registry_classifications_match_composition_contract() -> None:
    """Composition contract: exactly these tools carry ``prenode_specific``; the
    rest of ``graph.*`` is ``graph_walking`` (reads) or ``writeable_artifact``
    (writes)."""

    registry = collect_registry([graph_tools])
    prenode = {
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.classification == "prenode_specific"
    }
    walking = {
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.classification == "graph_walking"
    }
    writes = {
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.classification == "writeable_artifact"
    }
    assert prenode == {
        "graph.store_prenode",
        "graph.store_prenodes_batch",
        "graph.delete_prenode",
        "graph.get_my_prenodes",
        "graph.get_prenode",
        "graph.get_prenode_queue",
        "graph.mark_draft_resolved",
    }
    assert {"graph.get_node", "graph.search", "graph.get_subgraph"} <= walking
    assert {
        "graph.store_node",
        "graph.delete_node",
        "graph.flag_node",
        "graph.unflag_node",
    } <= writes


def test_graph_get_subgraph_description_cap_rejects_a_malformed_config_value() -> None:
    # A knob is user-editable JSON: a zero, a negative, a string or a bool would
    # each disable or corrupt the cap silently. Every one falls back to the
    # shipped default rather than reaching the formatter.
    default = DEFAULT_CONFIG["summaries"]["subgraph_description_display_cap"]
    for value in (0, -1, "120", 1.5, True, False, None, {}):
        backend = _backend()
        backend.store.load_config = lambda value=value: {
            "summaries": {"subgraph_description_display_cap": value}
        }
        graph_tools.graph_get_subgraph(backend, label="A", direction="upstream")
        _name, _args, kwargs = backend.formatting.invocations[-1]
        assert kwargs["description_cap"] == default, f"{value!r} was not rejected"

    # A missing `summaries` block, and a backend with no config at all.
    backend = _backend()
    backend.store.load_config = lambda: {}
    graph_tools.graph_get_subgraph(backend, label="A", direction="upstream")
    assert backend.formatting.invocations[-1][2]["description_cap"] == default


def _stable_node_item(label: str, **extra: Any) -> dict[str, Any]:
    """A batch item that would create ``label`` from nothing."""
    return {
        "label": label,
        "description": "d",
        "content": f"$ {label} $",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
        **extra,
    }


def test_graph_store_node_envelopes_a_non_string_text_field_on_the_update_path(
    project_root: Path,
) -> None:
    """The closing reproduction of the update-path crash: on an existing node a
    non-string ``description`` ran straight into ``.strip()`` and raised a bare
    ``AttributeError``, which is not an ``OpenPhysicsError`` and so left the
    envelope entirely — an agent met a traceback where the contract promises a
    rendered failure. Run against the real store and formatter, because the
    claim is about what the agent sees."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    graph_tools.graph_store_node(backend, **_stable_node_item("HORIZON_AREA"))

    text = graph_tools.graph_store_node(
        backend, label="HORIZON_AREA", description=[1, 2], may_update=True
    )

    assert "description must be a string." in text
    assert "Traceback" not in text
    assert store.get_node("HORIZON_AREA").node.description == "d"


def test_graph_store_node_refuses_an_existing_label_without_may_update(
    project_root: Path,
) -> None:
    """The refusal reaches the agent through the tool's own formatter, naming
    the flag that turns the write into a deliberate update."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    graph_tools.graph_store_node(backend, **_stable_node_item("HORIZON_AREA"))

    text = graph_tools.graph_store_node(
        backend, label="HORIZON_AREA", description="a second thought"
    )

    assert (
        "Label HORIZON_AREA already exists — pass may_update: true to modify it."
        in text
    )
    assert store.get_node("HORIZON_AREA").node.description == "d"

    accepted = graph_tools.graph_store_node(
        backend, label="HORIZON_AREA", description="a second thought", may_update=True
    )

    assert "Traceback" not in accepted
    assert store.get_node("HORIZON_AREA").node.description == "a second thought"


def test_graph_store_nodes_batch_accepts_may_update_as_an_item_key(
    project_root: Path,
) -> None:
    """The item-key allowlist admits the flag — without it the key would be
    reported as an unsupported field before the store ever saw it — and the
    collision is a per-item outcome the dependents skip behind."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    graph_tools.graph_store_nodes_batch(backend, nodes=[_stable_node_item("LANDED")])

    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[
            _stable_node_item("LANDED"),
            _stable_node_item("AFTER", dependencies=["LANDED"]),
        ],
    )

    assert (
        "nodes[0] (LANDED) failed: Label LANDED already exists — "
        "pass may_update: true to modify it." in text
    )
    assert "nodes[1] (AFTER) skipped: depends on failed item LANDED." in text

    accepted = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[
            _stable_node_item("LANDED", may_update=True, description="revised"),
            _stable_node_item("AFTER", dependencies=["LANDED"]),
        ],
    )

    assert "failed" not in accepted
    assert store.get_node("LANDED").node.description == "revised"


def test_an_agents_node_writes_leave_a_locked_nodes_tags_alone(
    project_root: Path,
) -> None:
    """The user edits a locked node's tags through their own route; an agent's
    tags go through a node write, which a locked node refuses. Through the two
    tools, against the real store and formatter: a write that changes only the
    tags is refused in the store's words, and the batch reports the item failed
    and writes nothing of it."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    store.store_node(actor="human", tags=["kept"], **_stable_node_item("LOCKED_RESULT"))
    store.judge_node(label="LOCKED_RESULT", verdict="NOISSUE", feedback="stands")
    store.lock_node(label="LOCKED_RESULT")
    assert store.get_node("LOCKED_RESULT").node.status == "locked"

    def written() -> tuple:
        node = store.get_node("LOCKED_RESULT").node
        return (node.tags, node.updated_at, len(store.get_change_log(limit=1000)))

    before = written()

    for tags in (["kept", "added"], [], ["replaced"]):
        text = graph_tools.graph_store_node(
            backend, label="LOCKED_RESULT", tags=tags, may_update=True
        )
        assert "Locked nodes are immutable." in text, text
        assert written() == before

    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[{"label": "LOCKED_RESULT", "tags": ["replaced"], "may_update": True}],
    )

    assert "nodes[0] (LOCKED_RESULT) failed: Locked nodes are immutable." in text, text
    assert written() == before


def test_graph_store_prenode_refuses_without_a_brief_target() -> None:
    """Every prenode belongs to a target, and the agent surface reads that target
    off the brief in hand. With no brief bound — or under a brief dispatched for
    no target — there is no loop to record the emission under, so the tool refuses
    naming `comm.get_brief` instead of emitting a target-less prenode."""
    backend = _backend()
    for brief in (
        None,
        ({"role_set": "calculator", "revision": 0}, "sub-1", "1"),
    ):
        backend.resolve_active_brief = lambda subagent_session_id=None, _b=brief: _b
        for text in (
            graph_tools.graph_store_prenode(
                backend, label_stem="area law stage", description="d", content="c"
            ),
            graph_tools.graph_store_prenodes_batch(
                backend,
                prenodes=[
                    {
                        "label_stem": "area law stage",
                        "description": "d",
                        "content": "c",
                    }
                ],
            ),
        ):
            assert text.startswith("<formatted:format_store_prenode")
            _, args, _ = backend.formatting.invocations[-1]
            assert args[0]["ok"] is False
            assert "comm.get_brief" in args[0]["errors"][0]["message"]
    assert all(name != "store_prenode" for name, _ in backend.store.calls)


def test_graph_store_prenode_passes_the_briefs_target_as_target() -> None:
    """The brief's target, revision and role-set reach the store writer; the
    agent never names any of the three."""
    backend = _backend()
    backend.resolve_active_brief = lambda subagent_session_id=None: (
        {
            "target_id": "target-0123456789abcdef",
            "revision": 2,
            "role_set": "calculator",
        },
        "sub-1",
        "1",
    )
    graph_tools.graph_store_prenode(
        backend, label_stem="area law stage", description="d", content="c"
    )
    _, kwargs = next(
        call for call in backend.store.calls if call[0] == "store_prenode"
    )
    assert kwargs["target"] == "target-0123456789abcdef"
    assert kwargs["revision"] == 2
    assert kwargs["role_set"] == "calculator"


@pytest.mark.explicit_node_target
def test_graph_store_node_create_refusal_names_the_lever_the_tool_has(
    project_root: Path,
) -> None:
    """These tools take no ``target``, so the create refusal an agent meets names
    the ``draft_handle`` of the Stage its product inherits the loop from, and
    attributes ``target`` to the human routes rather than offering it here.

    Against the real store and formatter, because the claim is about what the
    agent reads. The marker turns off the harness's default target: the refusal
    itself is the subject.
    """
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )

    text = graph_tools.graph_store_node(backend, **_stable_node_item("ORPHAN"))

    assert "graph.store_node rejected" in text
    assert "needs the draft_handle of the Stage it curates" in text
    assert "The human node routes may name a target instead" in text
    with pytest.raises(NotFoundError):
        store.get_node("ORPHAN")


@pytest.mark.explicit_node_target
def test_graph_store_nodes_batch_reports_a_stageless_create_per_item(
    project_root: Path, make_curatable
) -> None:
    """A stageless create is one item's outcome, not the batch's.

    Per ``daemon-api-contract.md`` the whole-batch refusals are the malformed
    ones — a duplicate label, an in-batch cycle, a non-object item; everything
    else is reported against the item that caused it, and the rest of the batch
    lands. The batch tool reaches the same writer ``POST /nodes/batch`` does, so
    both answer the same way.
    """
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    target = store.target_create(
        label="Batch fixture goal", deliverables=["a node"], actor="human"
    )
    handle = store.store_prenode(
        label_stem="batch fixture stage",
        description="d",
        content="c",
        target=target["id"],
    ).draft.draft_handle
    make_curatable(store, handle)

    text = graph_tools.graph_store_nodes_batch(
        backend,
        nodes=[
            _stable_node_item("CURATED", draft_handle=handle),
            _stable_node_item("ORPHAN"),
        ],
    )

    assert "Stored CURATED [provisional]" in text
    assert "nodes[1] (ORPHAN) failed:" in text
    assert "needs the draft_handle of the Stage it curates" in text
    assert store.get_node("CURATED").node is not None
    with pytest.raises(NotFoundError):
        store.get_node("ORPHAN")


def test_graph_store_node_records_a_replacement_on_a_resolved_stage(
    project_root: Path, make_curatable
) -> None:
    """The Curator's tool names a resolved draft's handle, as a repair's
    replacement does: the node is created as one more product of the Stage,
    its link marked, and the join recorded as the agent's. The narrative was
    edited after resolution, so the prenode's approval no longer counts; a
    resolved Stage takes the replacement without it. Against the real store
    and formatter, because the claim is about what the Curator's call does and
    reads back."""
    from openphysics import formatting

    store = ensure_project(project_root)
    backend = SimpleNamespace(
        store=store,
        formatting=formatting,
        resolve_active_brief=lambda session_id=None: None,
    )
    target = store.target_create(
        label="Replacement fixture goal", deliverables=["a node"], actor="human"
    )
    handle = store.store_prenode(
        label_stem="replacement fixture stage",
        description="d",
        content="c",
        target=target["id"],
    ).draft.draft_handle
    make_curatable(store, handle)
    graph_tools.graph_store_node(
        backend, **_stable_node_item("CURATED", draft_handle=handle)
    )
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    store.update_prenode_text(draft_handle=handle, field="content", value="c, revised")

    text = graph_tools.graph_store_node(
        backend, **_stable_node_item("REPLACEMENT", draft_handle=handle)
    )

    assert text == "Stored REPLACEMENT [provisional]."
    assert store.get_prenode(handle).target_labels == ["CURATED", "REPLACEMENT"]
    entry = store.stage_staleness()[handle]
    assert [
        (product["label"], product["reason"]) for product in entry["stale_products"]
    ] == [("REPLACEMENT", "moved")]
    joins = [
        (row.new_value, row.actor)
        for row in store.get_change_log(limit=50)
        if row.operation == "join_stage"
    ]
    assert joins == [(handle, "agent")]


def test_graph_get_context_passes_the_description_cap_from_config() -> None:
    backend = _backend()
    graph_tools.graph_get_context(backend, label="A")
    name, args, kwargs = backend.formatting.invocations[-1]
    assert name == "format_context"
    assert kwargs == {
        "description_cap": DEFAULT_CONFIG["summaries"]["context_description_display_cap"]
    }

    backend = _backend()
    backend.store.load_config = lambda: {
        "summaries": {"context_description_display_cap": 40}
    }
    graph_tools.graph_get_context(backend, label="A")
    assert backend.formatting.invocations[-1][2]["description_cap"] == 40


def test_graph_get_contexts_shares_one_seen_set_across_the_batch() -> None:
    # One read, one memory: every label's render receives the same set, so an
    # upstream node rendered for the first label is a revisit for the rest.
    backend = _backend()
    backend.store.load_config = lambda: {
        "summaries": {"context_description_display_cap": 33}
    }
    graph_tools.graph_get_contexts(backend, labels=["A", "B"])
    calls = [
        (name, kwargs)
        for name, _args, kwargs in backend.formatting.invocations
        if name == "format_context"
    ]
    assert len(calls) == 2
    seen_sets = [kwargs["seen"] for _name, kwargs in calls]
    assert seen_sets[0] is seen_sets[1]
    assert isinstance(seen_sets[0], set)
    assert all(kwargs["description_cap"] == 33 for _name, kwargs in calls)


def test_graph_get_context_description_cap_rejects_a_malformed_config_value() -> None:
    default = DEFAULT_CONFIG["summaries"]["context_description_display_cap"]
    for value in (0, -1, "120", 1.5, True, False, None, {}):
        backend = _backend()
        backend.store.load_config = lambda value=value: {
            "summaries": {"context_description_display_cap": value}
        }
        graph_tools.graph_get_context(backend, label="A")
        _name, _args, kwargs = backend.formatting.invocations[-1]
        assert kwargs["description_cap"] == default, f"{value!r} was not rejected"


# ── graph.get_topology ───────────────────────────────────────────────────────


def _topology_backend(rows: list[Any]) -> SimpleNamespace:
    backend = _backend()

    def get_topology(labels=None):
        backend.navigation.calls.append(("get_topology", {"labels": labels}))
        return list(rows)

    backend.navigation.get_topology = get_topology
    return backend


def test_graph_get_topology_serves_one_page_with_the_full_total() -> None:
    rows = [SimpleNamespace(label=f"N{index:03d}") for index in range(120)]
    backend = _topology_backend(rows)

    graph_tools.graph_get_topology(backend, offset=50)

    assert backend.navigation.calls[-1] == ("get_topology", {"labels": None})
    name, args, kwargs = backend.formatting.invocations[-1]
    assert name == "format_graph_get_topology"
    assert args[0] == rows[50:100]
    assert kwargs == {"labels": [], "total": 120, "offset": 50}


def test_graph_get_topology_page_size_comes_from_config() -> None:
    backend = _topology_backend([SimpleNamespace(label=f"N{i}") for i in range(30)])
    backend.store.load_config = lambda: {"summaries": {"nodes_by_status_page_size": 7}}

    graph_tools.graph_get_topology(backend)

    _name, args, _kwargs = backend.formatting.invocations[-1]
    assert len(args[0]) == 7


def test_graph_get_topology_passes_the_labels_once_each() -> None:
    backend = _topology_backend([SimpleNamespace(label="A")])

    graph_tools.graph_get_topology(backend, labels=["B", "A", "B"])

    assert backend.navigation.calls[-1] == ("get_topology", {"labels": ["B", "A"]})
    _name, _args, kwargs = backend.formatting.invocations[-1]
    assert kwargs["labels"] == ["B", "A"]


def test_graph_get_topology_reads_an_empty_label_list_as_no_labels() -> None:
    backend = _topology_backend([])

    graph_tools.graph_get_topology(backend, labels=[])

    assert backend.navigation.calls[-1] == ("get_topology", {"labels": None})
    _name, _args, kwargs = backend.formatting.invocations[-1]
    assert kwargs["labels"] == []


def test_graph_get_topology_refuses_a_bad_offset_or_labels() -> None:
    backend = _topology_backend([])
    for offset in (-1, True, 1.5):
        with pytest.raises(ValidationError, match="offset"):
            graph_tools.graph_get_topology(backend, offset=offset)
    for labels in ("TOP", ["TOP", 3], {"TOP": 1}):
        with pytest.raises(ValidationError, match="labels"):
            graph_tools.graph_get_topology(backend, labels=labels)
    assert not [call for call in backend.navigation.calls if call[0] == "get_topology"]


def test_graph_get_topology_is_a_graph_walking_read() -> None:
    metadata, _handler = collect_registry([graph_tools])["graph.get_topology"]
    assert metadata.classification == "graph_walking"
    assert list(metadata.signature.parameters) == ["labels", "offset"]
    assert metadata.signature.parameters["offset"].default == 0
    assert metadata.signature.parameters["labels"].default is None


def test_graph_get_topology_pages_walk_the_whole_listing() -> None:
    """Through the real order and render: each page's next call, followed,
    lists the rows that come next, and the pages together are the listing."""
    import openphysics.formatting as formatting
    from openphysics.common import NodeRecord
    from openphysics.navigation import NavigationEngine

    def node(label: str, *dependencies: str, status: str = "provisional") -> NodeRecord:
        return NodeRecord(
            label=label, description=label, content=label, status=status,
            review_state="unreviewed", reviewed_at=None, reviewed_by=None,
            flagged=False, flag_reason=None, created_at="t", updated_at="t",
            status_changed_at="t", status_changed_by="agent",
            dependencies=list(dependencies), tags=[], variables_introduced=[],
            variables_used=[], assumptions=[],
        )

    nodes = [node("BASE"), node("TRUSTED", "BASE", status="verified")]
    nodes += [node(f"STEP{index}", "TRUSTED") for index in range(5)]
    nodes.append(node("GOAL", *(f"STEP{index}" for index in range(5))))
    store = SimpleNamespace(
        list_nodes=lambda: list(nodes),
        load_config=lambda: {"summaries": {"nodes_by_status_page_size": 3}},
    )
    backend = SimpleNamespace(
        navigation=NavigationEngine(store), store=store, formatting=formatting
    )

    rows: list[str] = []
    call = {"labels": ["GOAL"], "offset": 0}
    pages = 0
    while True:
        text = graph_tools.graph_get_topology(backend, **call)
        pages += 1
        lines = text.splitlines()
        rows.extend(line.split(" ")[1] for line in lines[1:] if line[0].isdigit())
        if lines[-1] == "End of list":
            break
        assert lines[-1].startswith("Next page: graph.get_topology(labels=['GOAL'], offset=")
        call["offset"] = int(lines[-1].rsplit("offset=", 1)[1].rstrip(")"))
    assert pages == 3
    assert rows == ["BASE", *(f"STEP{index}" for index in range(5)), "GOAL"]


def test_the_three_author_reads_ask_for_what_changed_since() -> None:
    """The prenode read, the queue and the worklist read pass ``lapse_detail``,
    so a lapsed verdict on each names what moved."""
    backend = _backend()
    backend.store.get_prenode = lambda label: _draft_handle_record()
    graph_tools.graph_get_prenode(backend, label="draft:A")
    backend.navigation.get_prenode_queue = lambda *, include_resolved: [
        SimpleNamespace(draft_handle="draft:A")
    ]
    graph_tools.graph_get_prenode_queue(backend)
    backend.store.list_my_prenodes = lambda **kwargs: [
        SimpleNamespace(draft_handle="draft:A")
    ]
    graph_tools.graph_get_my_prenodes(backend)

    asked = [
        kwargs["lapse_detail"]
        for name, kwargs in backend.store.calls
        if name == "latest_closed_judgments"
    ]
    assert asked == [True, True, True]
