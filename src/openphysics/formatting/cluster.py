"""Agent-facing formatters for the ``cluster.*`` cluster-graph tools.

Each receives the success envelope ``{ok: true, ...}`` or, on a typed-error
rejection, ``{ok: false, errors: [{message}]}`` (the ``_typed`` wrapper routes
failures through the tool's own formatter too). Cluster nodes carry
``cluster_id, label, summary, member_ids, quality_warnings`` plus, when read,
the computed ``computed_quality_warnings`` and ``recently_changed_members``.
See ``_style`` for the house style.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._style import error_block


def _warning_kinds(
    warnings: Sequence[Any], *, drop_kinds: frozenset[str] = frozenset()
) -> list[str]:
    kinds: list[str] = []
    for warning in warnings or []:
        if isinstance(warning, Mapping):
            if str(warning.get("kind") or "") in drop_kinds:
                continue
            # The detail names the member at fault — the actionable content;
            # a bare kind slug says a problem exists but not where.
            kinds.append(str(warning.get("detail") or warning.get("kind") or warning))
        else:
            kinds.append(str(warning))
    return kinds


def _cluster_line(verb: str, cluster: Mapping[str, Any]) -> str:
    """Identity + derived state for a write confirmation.

    Drops the caller-supplied summary/membership; surfaces the resulting member
    count and the computed quality warnings (the signal the agent can't
    reconstruct from its own inputs)."""
    members = cluster.get("member_ids") or []
    warnings = _warning_kinds(cluster.get("computed_quality_warnings") or cluster.get("quality_warnings") or [])
    line = f"{verb} {cluster.get('cluster_id')} — {_members(len(members))}."
    if warnings:
        line += f" Quality warnings: {', '.join(warnings)}."
    return line


def _members(count: int) -> str:
    return f"{count} member{'s' if count != 1 else ''}"


def format_cluster_get_index(result: Mapping[str, Any]) -> str:
    """``cluster.get_index`` — ``{ok, clusters, revision}`` map index."""
    if not result.get("ok"):
        return error_block("cluster.get_index rejected", result.get("errors"))
    clusters = result.get("clusters") or []
    if not clusters:
        return f"Cluster index (rev {result.get('revision')}): no clusters."
    count = len(clusters)
    lines = [
        f"Cluster index (rev {result.get('revision')}): "
        f"{count} cluster{'s' if count != 1 else ''}"
    ]
    for cluster in clusters:
        flags: list[str] = []
        if not cluster.get("has_summary"):
            flags.append("no summary")
        warning_count = cluster.get("quality_warning_count") or 0
        if warning_count:
            flags.append(f"{warning_count} warning{'s' if warning_count != 1 else ''}")
        suffix = f" [{', '.join(flags)}]" if flags else ""
        # The label defaults to the id stem at creation; the same string twice
        # is one string.
        cluster_id = str(cluster.get("cluster_id") or "")
        label = cluster.get("label")
        label_text = (
            f" — {label}" if label and str(label) != cluster_id.split(":", 1)[-1] else ""
        )
        lines.append(
            f"  - {cluster_id}{label_text} "
            f"({_members(cluster.get('member_count') or 0)}){suffix}"
        )
    return "\n".join(lines)


def format_cluster_get_cluster(result: Mapping[str, Any]) -> str:
    """``cluster.get_cluster`` — ``{ok, cluster, edges, revision}``."""
    if not result.get("ok"):
        return error_block("cluster.get_cluster rejected", result.get("errors"))
    cluster = result.get("cluster") or {}
    members = cluster.get("member_ids") or []
    cluster_id = str(cluster.get("cluster_id") or "")
    label = cluster.get("label")
    label_text = (
        f" — {label}" if label and str(label) != cluster_id.split(":", 1)[-1] else ""
    )
    lines = [
        f"Cluster: {cluster_id}{label_text} (rev {result.get('revision')})",
        # An absent summary stays visible: filling it is Cartographer work —
        # and it makes the missing_summary warning kind redundant here.
        f"Summary: {cluster.get('summary') or '(none)'}",
        f"Members ({len(members)}): {', '.join(members) if members else '(none)'}",
    ]
    warnings = _warning_kinds(
        cluster.get("computed_quality_warnings") or [],
        drop_kinds=frozenset({"missing_summary"}),
    )
    if warnings:
        lines.append(f"Quality warnings: {', '.join(warnings)}")
    changed = cluster.get("recently_changed_members") or []
    if changed:
        lines.append(f"Recently changed members: {', '.join(changed)}")
    edges = result.get("edges") or []
    if edges:
        lines.append("Edges:")
        for edge in edges:
            # direction and rev=0 are both derivable from the counts.
            fwd = edge.get("forward_count") or 0
            rev = edge.get("reverse_count") or 0
            counts = f"fwd={fwd}" + (f" rev={rev}" if rev else "")
            lines.append(
                f"  - {edge.get('from_cluster_id')} -> {edge.get('to_cluster_id')} {counts}"
            )
    return "\n".join(lines)


def format_cluster_store_cluster(result: Mapping[str, Any]) -> str:
    """``cluster.store_cluster`` — ``{ok, cluster}`` for the upserted cluster."""
    if not result.get("ok"):
        return error_block("cluster.store_cluster rejected", result.get("errors"))
    return _cluster_line("Stored", result.get("cluster") or {})


def format_cluster_delete_cluster(result: Mapping[str, Any]) -> str:
    """``cluster.delete_cluster`` — ``{ok, cluster, deleted}`` for the removed cluster."""
    if not result.get("ok"):
        return error_block("cluster.delete_cluster rejected", result.get("errors"))
    cluster = result.get("cluster") or {}
    members = cluster.get("member_ids") or []
    return f"Deleted {cluster.get('cluster_id')} ({_members(len(members))} released)."
