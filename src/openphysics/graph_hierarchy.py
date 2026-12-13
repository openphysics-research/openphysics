"""Canonical hierarchy facts for the graph viewer.

The gallery's hierarchy extractor is intentionally a characterization oracle,
but the live graph must derive the same facts from the production store.  This
module owns that read-side derivation.  In particular, a node's first Stage is
semantic provenance, not simply the first draft-resolution row that happens to
mention it: exact report links win, followed by a creation-window match and
then the documented legacy fallbacks.

The returned mapping is the JSON-shaped ``GraphHierarchyPayloadV1`` contract.
It deliberately contains no database row ids and hashes only its canonical
fields, so inserting rows in a different order does not change ``identity``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .common import stable_hash


SCHEMA_VERSION = 1


def _resolution_time_key(stage: Mapping[str, Any]) -> tuple[bool, str, str, str]:
    """The gallery extractor's deterministic Stage ordering key."""

    timestamp = stage["resolved_at"] or stage["updated_at"] or stage["created_at"]
    return (
        timestamp is None,
        timestamp or "",
        stage["created_at"] or "",
        stage["handle"],
    )


def _creation_window_contains(
    stage: Mapping[str, Any], created_at: str | None
) -> bool:
    if created_at is None or stage["created_at"] is None:
        return False
    end = stage["resolved_at"] or stage["updated_at"]
    return end is not None and stage["created_at"] <= created_at <= end


def _stage_provenance(
    *,
    node: Mapping[str, Any],
    handles: list[str],
    stages_by_handle: Mapping[str, Mapping[str, Any]],
    stage_origin_reports: Mapping[str, str | None],
) -> dict[str, Any]:
    """Classify one node's Stage links using the canonical gallery semantics."""

    ordered_handles = sorted(
        set(handles), key=lambda handle: _resolution_time_key(stages_by_handle[handle])
    )
    if not ordered_handles:
        return {
            "stage_handles": [],
            "origin_stage_handle": None,
            "origin_stage_method": "no-stage-membership",
            "origin_stage_ambiguous": False,
            "origin_stage_candidate_handles": [],
            "update_stage_handles": [],
            "pre_origin_stage_handles": [],
        }

    origin_report_id = node["origin_report_id"]
    exact = [
        handle
        for handle in ordered_handles
        if origin_report_id is not None
        and stage_origin_reports[handle] is not None
        and stage_origin_reports[handle] == origin_report_id
    ]
    if exact:
        candidates = exact
        method = "origin-report-match"
    else:
        window = [
            handle
            for handle in ordered_handles
            if _creation_window_contains(stages_by_handle[handle], node["created_at"])
        ]
        if window:
            candidates = window
            method = "creation-window-fallback"
        else:
            node_created_at = node["created_at"]
            if node_created_at is not None and all(
                stages_by_handle[handle]["created_at"] is not None
                and stages_by_handle[handle]["created_at"] > node_created_at
                for handle in ordered_handles
            ):
                return {
                    "stage_handles": ordered_handles,
                    "origin_stage_handle": None,
                    "origin_stage_method": "predates-all-membership-stages",
                    "origin_stage_ambiguous": False,
                    "origin_stage_candidate_handles": [],
                    "update_stage_handles": ordered_handles,
                    "pre_origin_stage_handles": [],
                }
            candidates = ordered_handles
            method = "earliest-resolved-at-fallback"

    origin_handle = min(
        candidates, key=lambda handle: _resolution_time_key(stages_by_handle[handle])
    )
    origin_index = ordered_handles.index(origin_handle)
    return {
        "stage_handles": ordered_handles,
        "origin_stage_handle": origin_handle,
        "origin_stage_method": method,
        "origin_stage_ambiguous": len(candidates) > 1,
        "origin_stage_candidate_handles": sorted(
            candidates,
            key=lambda handle: _resolution_time_key(stages_by_handle[handle]),
        ),
        "update_stage_handles": ordered_handles[origin_index + 1 :],
        "pre_origin_stage_handles": ordered_handles[:origin_index],
    }


def _product_payload(product: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "label": product["label"] or product["label_snapshot"],
        "label_snapshot": product["label_snapshot"],
        "sort_order": product["sort_order"],
    }


def _target_label_key(value: Any) -> str:
    """Match target labels as the targets store does for uniqueness."""

    return " ".join(str(value).strip().split()).casefold()


def _target_dependency_ids(
    targets: Sequence[Mapping[str, Any]],
) -> dict[str, list[str]]:
    """Resolve target dependency labels to stable target IDs.

    ``list_targets`` deliberately exposes the authored label references.  The
    hierarchy contract is ID-based, so derive the mapping from this same read
    snapshot and reject dangling references instead of emitting an invalid
    hierarchy graph.  Existing IDs are accepted as-is for migrated databases.
    """

    ids = {str(target["id"]) for target in targets}
    labels: dict[str, str] = {}
    for target in sorted(targets, key=lambda item: (str(item["id"]), str(item["label"]))):
        key = _target_label_key(target["label"])
        target_id = str(target["id"])
        previous = labels.get(key)
        if previous is not None and previous != target_id:
            raise ValueError(f"duplicate target label in hierarchy source: {target['label']!r}")
        labels[key] = target_id

    resolved: dict[str, list[str]] = {}
    for target in targets:
        target_id = str(target["id"])
        dependencies: list[str] = []
        for raw_dependency in target.get("dependencies") or []:
            dependency = str(raw_dependency).strip()
            dependency_id = (
                labels.get(_target_label_key(dependency))
                or (dependency if dependency in ids else None)
            )
            if dependency_id is None:
                raise ValueError(
                    f"target {target_id!r} has dangling dependency {raw_dependency!r}"
                )
            dependencies.append(dependency_id)
        resolved[target_id] = dependencies
    return resolved


def _goal_payload(
    target: Mapping[str, Any], *, dependencies: Sequence[str] | None = None
) -> dict[str, Any]:
    """Project the target read onto the intentionally smaller hierarchy shape."""

    return {
        "id": target["id"],
        "label": target["label"],
        "state": target["state"],
        "active": bool(target["active"]),
        "dependencies": list(
            target.get("dependencies") or [] if dependencies is None else dependencies
        ),
        "created_at": target["created_at"],
        "updated_at": target.get("last_modified_at", target.get("updated_at")),
    }


def derive_graph_hierarchy(
    snapshot: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Purely derive the canonical hierarchy payload from captured source rows.

    Stable graph nodes are represented in ``node_homes``; prenodes remain part
    of the ordinary graph node payload but are not resolution products and thus
    have no hierarchy home.  Stage and product order is independent of SQLite
    insertion order and follows the gallery extractor's canonical keys.
    """

    # A full graph-view snapshot nests hierarchy source rows under ``hierarchy``;
    # accepting the legacy source shape keeps this derivation useful to callers
    # that already capture only the hierarchy tables.
    source = snapshot.get("hierarchy", snapshot)
    if not isinstance(source, Mapping):
        raise TypeError("graph hierarchy snapshot must contain mapping source rows")
    if targets is None:
        captured_targets = snapshot.get("targets", ())
        if not isinstance(captured_targets, Sequence) or isinstance(
            captured_targets, (str, bytes)
        ):
            raise TypeError("graph hierarchy snapshot targets must be a sequence")
        targets = captured_targets
    target_dependency_ids = _target_dependency_ids(targets)
    goals = [
        _goal_payload(
            target,
            dependencies=target_dependency_ids[str(target["id"])],
        )
        for target in targets
    ]
    goals.sort(key=lambda goal: (goal["created_at"], goal["id"]))

    # The draft records intentionally expose a compact queue view, not the raw
    # resolution rows.  The store-owned snapshot keeps label snapshots, sort
    # order, missing-node rows, and provenance inputs auditable without leaking
    # sqlite.Row objects into this semantic projection.
    stage_rows = source["stages"]
    product_rows = source["products"]
    node_rows = source["nodes"]

    stages_by_handle: dict[str, dict[str, Any]] = {}
    for row in stage_rows:
        handle = row["draft_handle"]
        # Draft ``updated_at`` is nullable in the physical schema.  The wire
        # contract is not: use creation as the display/update timestamp while
        # retaining the raw nullable value for the provenance window/key.
        stages_by_handle[handle] = {
            "handle": handle,
            "description": row["description"] or "",
            "state": row["resolution_state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "resolved_at": row["resolved_at"],
            "wire_updated_at": row["updated_at"] or row["created_at"],
            "target_id": row["target_id"],
            "origin_provenance_report_id": row["origin_provenance_report_id"],
            "products_raw": [],
        }

    # Keep the SQL result's deterministic per-stage product order while making
    # the grouping independent of draft handle insertion order.
    for row in product_rows:
        handle = row["draft_handle"]
        stage = stages_by_handle.get(handle)
        if stage is None:
            # Foreign keys normally make this impossible, but a malformed or
            # migrated database should fail loudly rather than silently losing
            # a resolution membership (the gallery extractor does the same).
            raise ValueError(
                f"resolution product refers to unknown draft handle {handle!r}"
            )
        stage["products_raw"].append(
            {
                "node_id": row["resolved_node_id"],
                "label": row["current_label"],
                "label_snapshot": row["resolved_label_snapshot"],
                "sort_order": row["sort_order"],
            }
        )

    stages_ordered = sorted(stages_by_handle.values(), key=_resolution_time_key)
    stage_origin_reports = {
        stage["handle"]: stage["origin_provenance_report_id"]
        for stage in stages_ordered
    }

    # A node may be linked to several draft handles.  The membership relation
    # is deliberately assembled from raw rows, including links to deleted rows;
    # only stable nodes are emitted as hierarchy homes, matching the gallery
    # extractor and the fact that the graph's prenodes are not products.
    memberships: dict[int, list[str]] = {}
    for stage in stages_ordered:
        for product in stage["products_raw"]:
            node_id = product["node_id"]
            if node_id is not None:
                memberships.setdefault(node_id, []).append(stage["handle"])

    nodes_by_id: dict[int, dict[str, Any]] = {}
    for row in node_rows:
        nodes_by_id[row["node_id"]] = {
            "node_id": row["node_id"],
            "label": row["label"],
            "target_id": row["target_id"],
            "created_at": row["created_at"],
            "origin_report_id": row["origin_report_id"],
        }

    provenance_by_node: dict[int, dict[str, Any]] = {}
    node_homes: list[dict[str, Any]] = []
    for node in nodes_by_id.values():
        provenance = _stage_provenance(
            node=node,
            handles=memberships.get(node["node_id"], []),
            stages_by_handle=stages_by_handle,
            stage_origin_reports=stage_origin_reports,
        )
        provenance_by_node[node["node_id"]] = provenance
        node_homes.append(
            {
                "label": node["label"],
                "target_id": node["target_id"],
                **provenance,
            }
        )
    node_homes.sort(key=lambda home: home["label"])

    stages: list[dict[str, Any]] = []
    for stage in stages_ordered:
        buckets: dict[str, list[dict[str, Any]]] = {
            "products": [],
            "update_products": [],
            "pre_origin_products": [],
            "unclassified_products": [],
        }
        for product in stage["products_raw"]:
            node = nodes_by_id.get(product["node_id"])
            if node is None:
                bucket = "unclassified_products"
            else:
                provenance = provenance_by_node[node["node_id"]]
                if provenance["origin_stage_handle"] == stage["handle"]:
                    bucket = "products"
                elif stage["handle"] in provenance["update_stage_handles"]:
                    bucket = "update_products"
                elif stage["handle"] in provenance["pre_origin_stage_handles"]:
                    bucket = "pre_origin_products"
                else:
                    bucket = "unclassified_products"
            buckets[bucket].append(_product_payload(product))

        stages.append(
            {
                "handle": stage["handle"],
                "description": stage["description"],
                "state": stage["state"],
                "target_id": stage["target_id"],
                "created_at": stage["created_at"],
                "updated_at": stage["wire_updated_at"],
                "resolved_at": stage["resolved_at"],
                "products": buckets["products"],
                "update_products": buckets["update_products"],
                "pre_origin_products": buckets["pre_origin_products"],
                "unclassified_products": buckets["unclassified_products"],
            }
        )

    canonical = {
        "schema_version": SCHEMA_VERSION,
        "goals": goals,
        "stages": stages,
        "node_homes": node_homes,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "identity": stable_hash(canonical),
        "goals": goals,
        "stages": stages,
        "node_homes": node_homes,
    }



def build_graph_hierarchy(store: Any) -> dict[str, Any]:
    """Read and derive the canonical hierarchy payload from an OpenPhysics store.

    The production store exposes the atomic graph-view snapshot.  The fallback
    retains compatibility with small test doubles and older store adapters.
    """

    get_view = getattr(store, "get_graph_view_snapshot", None)
    if get_view is not None:
        return derive_graph_hierarchy(get_view())
    return derive_graph_hierarchy(
        store.get_graph_hierarchy_snapshot(), targets=store.list_targets()
    )


__all__ = ["SCHEMA_VERSION", "build_graph_hierarchy", "derive_graph_hierarchy"]
