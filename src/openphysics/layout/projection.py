"""Project one graph-view snapshot into the native layout request shape.

The projection owns only the immutable input identity and the small metadata
scene needed to pair a native display with the source it describes.  Database
row numbers are used to join provenance rows locally; the transport contains
only stable node, Stage, and Goal identities.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..common import stable_hash
from ..graph_hierarchy import _resolution_time_key, _stage_provenance


PROJECTION_VERSION = 2
TRANSPORT_VERSION = 3
_AUTHORED_GOAL_PREFIX = "aG:"
_SYNTHETIC_GOAL_ID = "uG:unlisted"
_AUTHORED_STAGE_PREFIX = "aS:"
_SYNTHETIC_STAGE_PREFIX = "uS:"


@dataclass(frozen=True, slots=True)
class ProjectedSnapshot:
    """A native request paired with the source metadata that produced it."""

    request: dict[str, Any]
    fingerprint: str
    scene: dict[str, Any]


def _field(value: Any, name: str, *, default: Any = ...) -> Any:
    if isinstance(value, Mapping):
        if name in value:
            return value[name]
    elif hasattr(value, name):
        return getattr(value, name)
    if default is not ...:
        return default
    raise ValueError(f"layout snapshot is missing {name!r}")


def _sequence(value: Any, name: str) -> Sequence[Any]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"layout snapshot {name} must be a sequence")
    return value


def _stable_id(value: Any, subject: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError(f"{subject} must be a nonempty string without NUL")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{subject} must be valid UTF-8") from exc
    if len(encoded) > 4096:
        raise ValueError(f"{subject} exceeds the native 4096-byte ID limit")
    return value


def _layout_id(prefix: str, source_id: str, subject: str) -> str:
    """Tag an authored identity injectively and validate the native length."""

    return _stable_id(f"{prefix}{source_id}", subject)


def _unlisted_stage_id(goal_id: str) -> str:
    """Stable per-Goal synthetic identity, disjoint from tagged authored IDs."""

    digest = hashlib.sha256(goal_id.encode("utf-8")).hexdigest()
    return f"{_SYNTHETIC_STAGE_PREFIX}{digest}"


def _plain_options(options: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(options, Mapping):
        raise TypeError("layout options must be a mapping")
    try:
        # A JSON round trip both detaches the request from caller-owned objects
        # and rejects values the JavaScript transport cannot represent.
        result = json.loads(json.dumps(dict(options), allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise TypeError("layout options must contain only JSON values") from exc
    if not isinstance(result, dict):
        raise TypeError("layout options must be a mapping")
    return result


def _content_preview(content: Any) -> str:
    """Match the graph endpoint's bounded preview without retaining full bodies."""

    if content is None:
        return ""
    if not isinstance(content, str):
        raise ValueError("node content must be a string")
    text = content.strip()
    if len(text) > 460:
        text = text[:460].rsplit(" ", 1)[0] + " …"
    return text


def project_snapshot(
    snapshot: Mapping[str, Any], options: Mapping[str, Any]
) -> ProjectedSnapshot:
    """Normalize a store graph-view snapshot for ``OPINPUT2``.

    The source snapshot is expected to be the atomic result of
    ``get_graph_view_snapshot``: its top-level ``nodes`` and ``targets`` and
    nested raw ``hierarchy`` rows must come from the same read transaction.
    The returned request uses generation 1 as a placeholder; the coordinator
    assigns the durable invocation generation later.
    """

    if not isinstance(snapshot, Mapping):
        raise TypeError("graph snapshot must be a mapping")
    source = snapshot.get("hierarchy")
    if not isinstance(source, Mapping):
        raise ValueError("graph snapshot must include raw hierarchy rows")

    target_rows = _sequence(snapshot.get("targets"), "targets")
    source_stages = _sequence(source.get("stages"), "hierarchy.stages")
    products = _sequence(source.get("products"), "hierarchy.products")
    source_nodes = _sequence(source.get("nodes"), "hierarchy.nodes")
    graph_nodes = _sequence(snapshot.get("nodes"), "nodes")

    target_by_id: dict[str, Mapping[str, Any]] = {}
    for index, row in enumerate(target_rows):
        if not isinstance(row, Mapping):
            raise TypeError(f"targets[{index}] must be a mapping")
        target_id = _stable_id(row.get("id"), f"targets[{index}].id")
        if target_id in target_by_id:
            raise ValueError(f"duplicate Goal identity {target_id!r}")
        target_by_id[target_id] = row

    raw_nodes_by_id: dict[int, dict[str, Any]] = {}
    raw_nodes_by_label: dict[str, dict[str, Any]] = {}
    raw_nodes_by_uid: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(source_nodes):
        if not isinstance(row, Mapping):
            raise TypeError(f"hierarchy.nodes[{index}] must be a mapping")
        row_id = row.get("node_id")
        if not isinstance(row_id, int) or isinstance(row_id, bool):
            raise ValueError(f"hierarchy.nodes[{index}].node_id must be an integer")
        uid = _stable_id(row.get("uid"), f"hierarchy.nodes[{index}].uid")
        label = row.get("label")
        if not isinstance(label, str) or not label:
            raise ValueError(f"hierarchy.nodes[{index}].label must be a nonempty string")
        if row_id in raw_nodes_by_id or label in raw_nodes_by_label or uid in raw_nodes_by_uid:
            raise ValueError("duplicate stable node row in hierarchy snapshot")
        target_id = row.get("target_id")
        if target_id is not None:
            target_id = _stable_id(target_id, f"hierarchy.nodes[{index}].target_id")
            if target_id not in target_by_id:
                raise ValueError(f"node {uid!r} refers to unknown Goal {target_id!r}")
        raw = {**row, "uid": uid, "label": label, "target_id": target_id}
        raw_nodes_by_id[row_id] = raw
        raw_nodes_by_label[label] = raw
        raw_nodes_by_uid[uid] = raw

    graph_nodes_by_label: dict[str, Any] = {}
    for index, node in enumerate(graph_nodes):
        label = _field(node, "label")
        if not isinstance(label, str) or not label:
            raise ValueError(f"nodes[{index}].label must be a nonempty string")
        if label in graph_nodes_by_label:
            raise ValueError(f"duplicate graph node label {label!r}")
        graph_nodes_by_label[label] = node

    # The raw hierarchy query contains stable products only. Prenodes remain in
    # the viewer's graph metadata but have no product UID/home and do not enter
    # this native layout graph.
    stable_graph_nodes = {
        label: node
        for label, node in graph_nodes_by_label.items()
        if _field(node, "status") != "prenode"
    }
    if stable_graph_nodes.keys() != raw_nodes_by_label.keys():
        raise ValueError("graph nodes and stable hierarchy nodes do not match")
    for label, node in stable_graph_nodes.items():
        raw = raw_nodes_by_label[label]
        node_target_id = _field(node, "target_id", default=None)
        if node_target_id is not None:
            node_target_id = _stable_id(node_target_id, f"node {raw['uid']!r} target_id")
            if node_target_id not in target_by_id:
                raise ValueError(f"node {raw['uid']!r} refers to unknown Goal {node_target_id!r}")
        if node_target_id != raw["target_id"]:
            raise ValueError(f"node {raw['uid']!r} disagrees across the graph snapshot")

    stages_by_handle: dict[str, dict[str, Any]] = {}
    authored_stage_ids: set[str] = set()
    for index, row in enumerate(source_stages):
        if not isinstance(row, Mapping):
            raise TypeError(f"hierarchy.stages[{index}] must be a mapping")
        handle = row.get("draft_handle")
        if not isinstance(handle, str) or not handle:
            raise ValueError(f"hierarchy.stages[{index}].draft_handle must be nonempty")
        if handle in stages_by_handle:
            raise ValueError(f"duplicate Stage handle {handle!r}")
        uid = _stable_id(row.get("uid"), f"Stage {handle!r} uid")
        if uid in authored_stage_ids:
            raise ValueError(f"duplicate Stage UID {uid!r}")
        authored_stage_ids.add(uid)
        target_id = row.get("target_id")
        if target_id is not None:
            target_id = _stable_id(target_id, f"Stage {handle!r} target_id")
            if target_id not in target_by_id:
                raise ValueError(f"Stage {handle!r} refers to unknown Goal {target_id!r}")
        stages_by_handle[handle] = {
            "handle": handle,
            "uid": uid,
            "target_id": target_id,
            "description": row.get("description") or "",
            "state": row.get("resolution_state"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "resolved_at": row.get("resolved_at"),
            "origin_provenance_report_id": row.get("origin_provenance_report_id"),
        }

    stages_ordered = sorted(stages_by_handle.values(), key=_resolution_time_key)
    stage_origin_reports = {
        stage["handle"]: stage["origin_provenance_report_id"]
        for stage in stages_ordered
    }
    memberships: dict[int, list[str]] = {}
    for index, product in enumerate(products):
        if not isinstance(product, Mapping):
            raise TypeError(f"hierarchy.products[{index}] must be a mapping")
        handle = product.get("draft_handle")
        if handle not in stages_by_handle:
            raise ValueError(f"resolution product refers to unknown Stage {handle!r}")
        node_id = product.get("resolved_node_id")
        node_uid = _stable_id(
            product.get("resolved_node_uid"),
            f"resolution product {handle!r} node UID",
        )
        if node_id is None:
            continue
        if not isinstance(node_id, int) or isinstance(node_id, bool):
            raise ValueError(f"resolution product {handle!r} has an invalid node ID")
        if node_id not in raw_nodes_by_id:
            raise ValueError(f"resolution product {handle!r} refers to unknown stable node {node_id}")
        if raw_nodes_by_id[node_id]["uid"] != node_uid:
            raise ValueError(
                f"resolution product {handle!r} node ID and UID disagree"
            )
        memberships.setdefault(node_id, []).append(handle)

    provenance_by_uid: dict[str, dict[str, Any]] = {}
    for row_id, raw_node in raw_nodes_by_id.items():
        try:
            provenance = _stage_provenance(
                node={
                    "created_at": raw_node.get("created_at"),
                    "origin_report_id": raw_node.get("origin_report_id"),
                },
                handles=memberships.get(row_id, []),
                stages_by_handle=stages_by_handle,
                stage_origin_reports=stage_origin_reports,
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"invalid Stage provenance for node {raw_node['uid']!r}") from exc
        provenance_by_uid[raw_node["uid"]] = provenance

    node_ids = [raw["uid"] for raw in raw_nodes_by_id.values()]
    if len(node_ids) != len(set(node_ids)):
        raise ValueError("duplicate stable node UID")

    needs_unlisted_goal = any(stage["target_id"] is None for stage in stages_ordered)
    for raw_node in raw_nodes_by_id.values():
        if (
            provenance_by_uid[raw_node["uid"]]["origin_stage_handle"] is None
            and raw_node["target_id"] is None
        ):
            needs_unlisted_goal = True
    goal_id_by_source_id = {
        goal_id: _layout_id(
            _AUTHORED_GOAL_PREFIX, goal_id, f"Goal {goal_id!r} layout identity"
        )
        for goal_id in target_by_id
    }
    goal_source_id_by_layout_id = {
        layout_id: source_id for source_id, layout_id in goal_id_by_source_id.items()
    }
    unlisted_goal_id = _SYNTHETIC_GOAL_ID if needs_unlisted_goal else None

    goals_by_id: dict[str, dict[str, Any]] = {}
    for source_goal_id, row in target_by_id.items():
        goal_id = goal_id_by_source_id[source_goal_id]
        goals_by_id[goal_id] = {
            "id": goal_id,
            "target_id": source_goal_id,
            "label": row.get("label"),
            "state": row.get("state"),
            "active": bool(row.get("active")),
            "dependencies": list(row.get("dependencies") or []),
            "created_at": row.get("created_at"),
            "updated_at": row.get("last_modified_at", row.get("updated_at")),
            "unlisted": False,
        }
    if unlisted_goal_id is not None:
        goals_by_id[unlisted_goal_id] = {
            "id": unlisted_goal_id,
            "target_id": None,
            "label": "Unlisted",
            "state": None,
            "active": False,
            "dependencies": [],
            "created_at": None,
            "updated_at": None,
            "unlisted": True,
        }

    if len({stage["uid"] for stage in stages_ordered}) != len(stages_ordered):
        raise ValueError("duplicate Stage UID")
    for stage in stages_ordered:
        stage["id"] = _layout_id(
            _AUTHORED_STAGE_PREFIX,
            stage["uid"],
            f"Stage {stage['handle']!r} layout identity",
        )
    stage_records_by_id: dict[str, dict[str, Any]] = {}
    stage_parent_goal: dict[str, str] = {}
    for stage in stages_ordered:
        source_goal_id = stage["target_id"]
        goal_id = (
            goal_id_by_source_id[source_goal_id]
            if source_goal_id is not None
            else unlisted_goal_id
        )
        if goal_id is None:
            raise ValueError(f"Stage {stage['handle']!r} has no layout Goal")
        stage_records_by_id[stage["id"]] = {
            "id": stage["id"],
            "uid": stage["uid"],
            "handle": stage["handle"],
            "description": stage["description"],
            "state": stage["state"],
            "target_id": source_goal_id,
            "goal_id": goal_id,
            "created_at": stage["created_at"],
            "updated_at": stage["updated_at"] or stage["created_at"],
            "resolved_at": stage["resolved_at"],
            "unlisted": False,
        }
        stage_parent_goal[stage["id"]] = goal_id

    stage_handle_to_id = {
        stage["handle"]: stage["id"] for stage in stages_ordered
    }
    unlisted_stage_by_goal: dict[str, str] = {}
    unlisted_goal_by_stage: dict[str, str] = {}
    unlisted_parent_by_uid: dict[str, str] = {}
    for raw_node in sorted(raw_nodes_by_id.values(), key=lambda row: row["uid"]):
        provenance = provenance_by_uid[raw_node["uid"]]
        origin_handle = provenance["origin_stage_handle"]
        if origin_handle is not None:
            if origin_handle not in stage_handle_to_id:
                raise ValueError(f"node {raw_node['uid']!r} names an unknown origin Stage")
            continue
        source_goal_id = raw_node["target_id"]
        goal_id = (
            goal_id_by_source_id[source_goal_id]
            if source_goal_id is not None
            else unlisted_goal_id
        )
        if goal_id is None:
            raise ValueError(f"node {raw_node['uid']!r} has no layout Goal")
        if goal_id not in unlisted_stage_by_goal:
            stage_id = _unlisted_stage_id(goal_id)
            previous_goal = unlisted_goal_by_stage.get(stage_id)
            if previous_goal is not None and previous_goal != goal_id:
                raise ValueError("synthetic Stage identity hash collision")
            unlisted_stage_by_goal[goal_id] = stage_id
            unlisted_goal_by_stage[stage_id] = goal_id
            stage_records_by_id[stage_id] = {
                "id": stage_id,
                "uid": None,
                "handle": None,
                "description": "",
                "state": None,
                "target_id": goal_source_id_by_layout_id.get(goal_id),
                "goal_id": goal_id,
                "created_at": None,
                "updated_at": None,
                "resolved_at": None,
                "unlisted": True,
            }
            stage_parent_goal[stage_id] = goal_id
        unlisted_parent_by_uid[raw_node["uid"]] = unlisted_stage_by_goal[goal_id]

    goal_ids_ordered = sorted(goals_by_id)
    stage_ids_ordered = sorted(stage_records_by_id)
    node_ids_ordered = sorted(node_ids)
    goal_index = {goal_id: index for index, goal_id in enumerate(goal_ids_ordered)}
    stage_index = {stage_id: index for index, stage_id in enumerate(stage_ids_ordered)}

    node_stage: dict[str, str] = {}
    for raw_node in raw_nodes_by_id.values():
        uid = raw_node["uid"]
        origin_handle = provenance_by_uid[uid]["origin_stage_handle"]
        if origin_handle is not None:
            node_stage[uid] = stage_handle_to_id[origin_handle]
        else:
            node_stage[uid] = unlisted_parent_by_uid[uid]

    label_to_uid = {
        label: raw_nodes_by_label[label]["uid"] for label in stable_graph_nodes
    }
    edge_pairs: list[tuple[str, str]] = []
    for label, node in stable_graph_nodes.items():
        top = label_to_uid[label]
        dependencies = _sequence(_field(node, "dependencies", default=()), f"node {top!r} dependencies")
        seen_dependencies: set[str] = set()
        for dependency in dependencies:
            if not isinstance(dependency, str) or not dependency:
                raise ValueError(f"node {top!r} has an invalid dependency label")
            if dependency in seen_dependencies:
                raise ValueError(f"node {top!r} repeats dependency {dependency!r}")
            seen_dependencies.add(dependency)
            bottom = label_to_uid.get(dependency)
            if bottom is None:
                raise ValueError(
                    f"node {top!r} depends on a node outside the stable graph: {dependency!r}"
                )
            if bottom == top:
                raise ValueError(f"node {top!r} has a self dependency")
            # Each top node is visited once, and its dependency labels were
            # checked for duplicates above, so this pair cannot repeat.
            edge_pairs.append((bottom, top))
    edges_ordered = sorted(edge_pairs)
    node_index = {uid: index for index, uid in enumerate(node_ids_ordered)}

    request = {
        "generation": 1,
        "options": _plain_options(options),
        "nodes": [
            {"id": uid, "parentStage": stage_index[node_stage[uid]]}
            for uid in node_ids_ordered
        ],
        "stages": [
            {
                "id": stage_id,
                "parentGoal": goal_index[stage_parent_goal[stage_id]],
            }
            for stage_id in stage_ids_ordered
        ],
        "goals": [{"id": goal_id} for goal_id in goal_ids_ordered],
        "edges": [
            {"bottom": node_index[bottom], "top": node_index[top]}
            for bottom, top in edges_ordered
        ],
    }

    stage_staleness = snapshot.get("stage_staleness") or {}
    if not isinstance(stage_staleness, Mapping):
        raise TypeError("stage_staleness must be a mapping")
    pending_proposals = snapshot.get("pending_proposals") or {}
    if not isinstance(pending_proposals, Mapping):
        raise TypeError("pending_proposals must be a mapping")
    scene_stages = []
    for stage_id in stage_ids_ordered:
        stage = stage_records_by_id[stage_id]
        record = dict(stage)
        handle = stage["handle"]
        if handle in stage_staleness:
            drift = stage_staleness[handle]
            if not isinstance(drift, Mapping):
                raise TypeError(f"stage staleness for {handle!r} must be a mapping")
            record["stale"] = bool(drift.get("stale"))
            record["stale_products"] = list(drift.get("stale_products") or [])
        scene_stages.append(record)

    scene_nodes = []
    for uid in node_ids_ordered:
        raw = raw_nodes_by_uid[uid]
        node = stable_graph_nodes[raw["label"]]
        dependencies = _sequence(
            _field(node, "dependencies", default=()), f"node {uid!r} dependencies"
        )
        scene_nodes.append(
            {
                "id": uid,
                "label": raw["label"],
                "status": _field(node, "status"),
                "description": _field(node, "description", default=""),
                "review_state": _field(node, "review_state", default=None),
                "flagged": bool(_field(node, "flagged", default=False)),
                "flag_reason": _field(node, "flag_reason", default=None),
                "flag_source": _field(node, "flag_source", default=None),
                "flag_source_label": _field(node, "flag_source_label", default=None),
                "flag_inherited_from": _field(
                    node, "flag_inherited_from",
                    default=_field(node, "flag_source_label", default=None),
                ),
                "dependencies": list(dependencies),
                "tags": list(_field(node, "tags", default=())),
                "created_at": _field(node, "created_at", default=None),
                "updated_at": _field(node, "updated_at", default=None),
                "paper_references": list(_field(node, "paper_references", default=())),
                "content_preview": _content_preview(_field(node, "content", default="")),
                "pending_proposals": list(pending_proposals.get(raw["label"], [])),
                "target_id": raw["target_id"],
                "stage_id": node_stage[uid],
                "goal_id": stage_parent_goal[node_stage[uid]],
            }
        )
    scene = {
        "goals": [goals_by_id[goal_id] for goal_id in goal_ids_ordered],
        "stages": scene_stages,
        "nodes": scene_nodes,
        "edges": [
            {"bottom": bottom, "top": top} for bottom, top in edges_ordered
        ],
    }
    try:
        # Snapshot dataclasses and SQLite-specific values must not escape as
        # renderer state. Keep the pairing metadata as plain detached JSON.
        scene = json.loads(json.dumps(scene, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise TypeError("layout scene metadata must contain only JSON values") from exc

    fingerprint = stable_hash(
        {
            "projection_version": PROJECTION_VERSION,
            "transport_version": TRANSPORT_VERSION,
            "options": request["options"],
            "goals": goal_ids_ordered,
            "stages": [
                {"id": stage_id, "goal_id": stage_parent_goal[stage_id]}
                for stage_id in stage_ids_ordered
            ],
            "nodes": [
                {"id": uid, "stage_id": node_stage[uid]}
                for uid in node_ids_ordered
            ],
            "edges": [{"bottom": bottom, "top": top} for bottom, top in edges_ordered],
        }
    )
    return ProjectedSnapshot(request=request, fingerprint=fingerprint, scene=scene)


__all__ = ["PROJECTION_VERSION", "ProjectedSnapshot", "project_snapshot"]
