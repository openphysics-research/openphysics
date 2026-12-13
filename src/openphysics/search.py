"""Ranked graph search over the store boundary."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Sequence

from .common import DEFAULT_SEARCH_WEIGHTS
from .errors import NotFoundError, ValidationError
from .navigation import NavigationStore, _build_reverse_edges, _min_depths, _node_map, _stable_nodes


@dataclass(slots=True)
class SearchResult:
    label: str
    status: str
    description: str
    matched_fields: list[str]
    score: float
    updated_at: str
    #: The cone this result was drawn from: ``"all"`` for a global search, else
    #: the scope label with the direction that narrowed it, so a scoped result
    #: set is legible as scoped without re-reading the request.
    scope: str = "all"
    scope_direction: str | None = None
    #: Flag state rides every listing surface — search is a primary discovery
    #: tool, so a flagged node must not read as clean here.
    flagged: bool = False
    flag_reason: str | None = None


def tokenize(value: str) -> list[str]:
    # Hyphen joins whitespace and underscore as a delimiter: hyphenated physics
    # prose ("One-loop") is common, and keeping the hyphen inside the token
    # loses the recall that "one loop" should have. Numeric tokens are
    # unaffected — the split is on separators only, so `1loop`, `2pt`, and `D4`
    # survive whole.
    return [token.lower() for token in re.split(r"[\s_\-]+", value) if token]


_CLUSTER_TOKEN_RE = re.compile(r"cluster:([A-Za-z0-9_\-]+)")


def extract_cluster_filters(query: str) -> tuple[list[str], str]:
    """Split ``cluster:<slug>`` filters out of a free-text query.

    Returns ``(cluster_ids, remaining_query)``. Used by :func:`search_graph` to
    intersect results with one or more clusters' transitive members.
    """
    cluster_ids = [f"cluster:{match.group(1)}" for match in _CLUSTER_TOKEN_RE.finditer(query)]
    remaining = _CLUSTER_TOKEN_RE.sub(" ", query).strip()
    return cluster_ids, remaining


def field_score(query_tokens: Sequence[str], value: str | Sequence[str]) -> float:
    if not query_tokens:
        return 0.0
    values = value if isinstance(value, Sequence) and not isinstance(value, str) else [value]
    field_tokens: list[str] = []
    for item in values:
        field_tokens.extend(tokenize(str(item)))
    if not field_tokens:
        return 0.0
    # Matching is token equality after splitting on whitespace and underscores,
    # lowercasing, preserving numeric tokens, and applying no stemming.
    # Substring containment across token boundaries is a different
    # relation and would let a coincidental label tie an exact one.
    present = set(field_tokens)
    matched = sum(1 for query_token in query_tokens if query_token in present)
    return matched / len(query_tokens)


#: The fields a caller may search, and the default subset. Both derive from the
#: search weight table; an unweighted field has no defined ranking contribution.
SEARCH_FIELDS: frozenset[str] = frozenset(DEFAULT_SEARCH_WEIGHTS)
SEARCH_DEFAULT_FIELDS: tuple[str, ...] = ("label", "tags", "description")


def _resolve_search_fields(fields: Sequence[str] | None) -> list[str]:
    """The field list to search, rejecting unknown names.

    ``None`` takes the default set. An explicit empty list is a caller error
    rather than a request for the default: silently defaulting hides a
    mis-built parameter, and an unknown name would otherwise score nothing and
    return an empty result indistinguishable from a genuine miss.
    """
    if fields is None:
        return list(SEARCH_DEFAULT_FIELDS)
    resolved = list(fields)
    if not resolved:
        raise ValidationError(
            f"fields must be a non-empty list; valid fields are {sorted(SEARCH_FIELDS)}"
        )
    unknown = [name for name in resolved if name not in SEARCH_FIELDS]
    if unknown:
        raise ValidationError(
            f"unknown search fields {sorted(set(unknown))}; "
            f"valid fields are {sorted(SEARCH_FIELDS)}"
        )
    return resolved


def scoped_labels(
    store: NavigationStore,
    *,
    scope: str,
    scope_direction: str,
) -> set[str]:
    if scope_direction not in {"upstream", "downstream"}:
        raise ValidationError("scope_direction must be 'upstream' or 'downstream'")
    nodes = _node_map(_stable_nodes(store))
    if scope not in nodes:
        raise NotFoundError(f"node '{scope}' not found")
    if scope_direction == "upstream":
        adjacency = {item.label: [dep for dep in item.dependencies if dep in nodes] for item in nodes.values()}
    else:
        adjacency = _build_reverse_edges(nodes)
    # Scope is a membership question: the labels the cone holds, the scope
    # label included. Cycles are disclosed by the walks that render them.
    return set(_min_depths(adjacency, scope))


def search_graph(
    store: NavigationStore,
    query: str,
    *,
    scope: str = "all",
    scope_direction: str = "upstream",
    fields: Sequence[str] | None = None,
    limit: int | None = 20,
    weights: Mapping[str, float] | None = None,
) -> list[SearchResult]:
    # `cluster:<slug>` tokens act as tag-list filters: they constrain
    # the result set to the
    # transitive members of those clusters and are then removed from the
    # free-text portion of the query.
    cluster_filters, query = extract_cluster_filters(query)
    query_tokens = tokenize(query)
    search_fields = _resolve_search_fields(fields)
    if not query_tokens and not cluster_filters:
        return []
    search_weights = {**DEFAULT_SEARCH_WEIGHTS, **(weights or {})}

    allowed_labels: set[str] | None = None
    if scope != "all":
        allowed_labels = scoped_labels(store, scope=scope, scope_direction=scope_direction)

    if cluster_filters:
        cluster_resolver = getattr(store, "transitive_cluster_members", None)
        if cluster_resolver is None:
            return []
        cluster_members: set[str] = set()
        for cluster_id in cluster_filters:
            cluster_members.update(cluster_resolver(cluster_id))
        if allowed_labels is None:
            allowed_labels = cluster_members
        else:
            allowed_labels = allowed_labels & cluster_members
        if not allowed_labels:
            return []

    results: list[SearchResult] = []
    for node in _stable_nodes(store):
        if allowed_labels is not None and node.label not in allowed_labels:
            continue
        matched_fields: list[str] = []
        score = 0.0
        for field_name in search_fields:
            value = getattr(node, field_name, None)
            if value is None:
                continue
            coverage = field_score(query_tokens, value)
            if coverage <= 0:
                continue
            matched_fields.append(field_name)
            score += coverage * search_weights.get(field_name, 1.0)
        # If the query was *only* cluster filters, score the cluster-restricted
        # set as cluster-matches so the result reflects the filter.
        if not query_tokens and cluster_filters:
            matched_fields.append("cluster")
            score = 1.0
        if score <= 0:
            continue
        results.append(
            SearchResult(
                label=node.label,
                status=node.status,
                description=node.description,
                matched_fields=matched_fields,
                score=score,
                updated_at=node.updated_at,
                scope=scope,
                # Direction only means something once a label narrows the set;
                # on a global search it would read as a constraint that is not
                # one.
                scope_direction=scope_direction if scope != "all" else None,
                flagged=node.flagged,
                flag_reason=node.flag_reason,
            )
        )
    results.sort(key=lambda item: item.label)
    results.sort(key=lambda item: item.updated_at, reverse=True)
    results.sort(key=lambda item: item.score, reverse=True)
    return results if limit is None else results[:limit]


class SearchEngine:
    """Mechanical wrapper exposing the documented search surface."""

    def __init__(self, store: NavigationStore, *, weights: Mapping[str, float] | None = None) -> None:
        self.store = store
        self.weights = dict(weights or {})

    def search_graph(
        self,
        query: str,
        *,
        scope: str = "all",
        scope_direction: str = "upstream",
        fields: Sequence[str] | None = None,
        limit: int | None = 20,
    ) -> list[SearchResult]:
        return search_graph(
            self.store,
            query,
            scope=scope,
            scope_direction=scope_direction,
            fields=fields,
            limit=limit,
            weights=self.weights,
        )
